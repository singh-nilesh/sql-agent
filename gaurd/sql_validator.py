"""
sql_validator.py
=================
Stage 2 of the Enterprise NL2SQL Compliance Framework: the **AST Validator**.

Purpose
-------
Runs *after* `sql_rewriter.SQLRewriter` has normalized the SQL to enterprise
standards. This stage inspects the (already-rewritten) SQLGlot AST and
reports every compliance/safety/performance violation it finds. **It never
mutates the AST and never rewrites SQL** -- rewriting is Stage 1's job.

Design contract
----------------
* Stage 2 (this module) **never rewrites**. Validators are read-only.
* Stage 2 **never raises** to the caller: parse failures and individual
  validator failures are captured in `ValidationResult.errors`; the overall
  call always returns a `ValidationResult`.
* Every check is implemented as an independent, single-purpose `Validator`
  subclass so checks can be added, removed, or tuned via `ValidationContext`
  without touching the orchestrator.
* No regular expressions are used to inspect SQL -- every check walks the
  SQLGlot AST (`sqlglot.expressions`).

Pipeline
--------
    (rewritten) SQL string
        -> sqlglot.parse()                     (AST, single-statement enforced)
        -> SchemaValidator
        -> JoinValidator
        -> AggregateValidator
        -> SecurityValidator
        -> PerformanceValidator
        -> ValidationResult(is_valid, violations)

Reference: https://sqlglot.com/sqlglot.html

Version-compatibility note
----------------------------
Table/FROM-clause discovery is version-sensitive across SQLGlot releases
(the `Select.args` key holding the FROM clause changed name between
releases). This is handled centrally by `sql_rewriter._get_from_clause()`,
which both this module and `sql_rewriter.py` import/use -- see that
function's docstring for the empirically-verified version details. Do not
read `select.args.get("from")` directly anywhere in this file; always go
through `_get_from_clause()`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, List, Optional, Type, Union, Sequence, Dict, Set

import sqlglot
from sqlglot import exp

from sql_rewriter import (
    DATE_TYPES,
    LOB_TYPES,
    STRING_TYPES,
    SchemaCatalog,
    TableAliasResolver,
    _owner_select,
    _safe_types,
    _table_name,
    _table_alias,
    _column_qualifier,
    _column_name,
    _get_from_clause,
)

__all__ = [
    "Severity",
    "Violation",
    "ValidationResult",
    "ValidationContext",
    "Validator",
    "SchemaValidator",
    "JoinValidator",
    "AggregateValidator",
    "SecurityValidator",
    "PerformanceValidator",
    "SQLValidator",
]

logger = logging.getLogger("nl2sql.validator")
logger.addHandler(logging.NullHandler())


def _cte_names(ast: exp.Expression) -> Set[str]:
    """
    Collect the lowercase names of every CTE (`WITH name AS (...)`) defined
    anywhere in the statement. These are derived-table names, not physical
    tables, so SchemaValidator must not flag references to them as "unknown
    table" / "unknown column" the way it would for a genuinely unrecognized
    table. We deliberately do not try to infer a CTE's *output* column
    list here (that would require recursively resolving the CTE's own
    SELECT projections against the schema); we only avoid false-positive
    "unknown table" errors for CTE references themselves.
    """
    names: Set[str] = set()
    for with_ in ast.find_all(exp.With):
        for cte in with_.expressions:
            name = getattr(cte, "alias_or_name", "") or ""
            if name:
                names.add(name.lower())
    return names


class Severity:
    """Violation severity levels. ERROR => `ValidationResult.is_valid` becomes False."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


@dataclass
class Violation:
    """A single compliance/safety/performance finding."""

    rule: str
    severity: str
    message: str
    location: Optional[str] = None
    suggestion: Optional[str] = None

    def __str__(self) -> str:  # pragma: no cover - convenience only
        loc = f" [{self.location}]" if self.location else ""
        fix = f" -- FIX: {self.suggestion}" if self.suggestion else ""
        return f"{self.severity} ({self.rule}){loc}: {self.message}{fix}"


@dataclass
class ValidationResult:
    """Outcome of running `SQLValidator.validate()`."""

    is_valid: bool
    violations: List[Violation] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def error_violations(self) -> List[Violation]:
        return [v for v in self.violations if v.severity == Severity.ERROR]

    @property
    def warning_violations(self) -> List[Violation]:
        return [v for v in self.violations if v.severity == Severity.WARNING]

    def summary(self) -> str:
        lines = [f"is_valid={self.is_valid}"]
        lines.extend(str(v) for v in self.violations)
        lines.extend(f"INTERNAL_ERROR: {e}" for e in self.errors)
        return "\n".join(lines)

    def to_llm_feedback(self, sql: Optional[str] = None) -> str:
        """
        Render violations as a correction prompt suitable for feeding back to
        the LLM that generated the SQL, so it can produce a corrected query.
        Only ERROR-severity violations block execution; WARNINGs are
        included too since fixing them is still desirable, but are clearly
        separated so the LLM knows which findings are blocking.

        Returns an empty string when there is nothing to report (i.e. the
        query is fully valid with zero violations).
        """
        if self.is_valid and not self.violations:
            return ""

        lines: List[str] = []
        if sql:
            lines.append("The following SQL query failed compliance validation:")
            lines.append(sql.strip())
            lines.append("")

        errors = self.error_violations
        warnings = self.warning_violations

        if errors:
            lines.append(f"BLOCKING ISSUES ({len(errors)}) -- the query cannot run until these are fixed:")
            for i, v in enumerate(errors, 1):
                lines.append(f"{i}. [{v.rule}] {v.message}")
                if v.location:
                    lines.append(f"   Location: {v.location}")
                if v.suggestion:
                    lines.append(f"   How to fix: {v.suggestion}")
            lines.append("")

        if warnings:
            lines.append(f"NON-BLOCKING WARNINGS ({len(warnings)}) -- please fix if possible:")
            for i, v in enumerate(warnings, 1):
                lines.append(f"{i}. [{v.rule}] {v.message}")
                if v.location:
                    lines.append(f"   Location: {v.location}")
                if v.suggestion:
                    lines.append(f"   How to fix: {v.suggestion}")
            lines.append("")

        if self.errors:
            lines.append("INTERNAL VALIDATOR ERRORS (validation itself could not fully complete):")
            lines.extend(f"- {e}" for e in self.errors)
            lines.append("")

        lines.append("Please regenerate the SQL query, resolving every BLOCKING ISSUE above.")
        return "\n".join(lines)


@dataclass
class ValidationContext:
    """Runtime configuration shared by all validators for a single invocation."""

    schema: SchemaCatalog
    require_table_alias: bool = True
    max_joins: int = 6
    tenant_column: Optional[str] = None
    tenant_value: Optional[Any] = None
    forbid_select_star: bool = True
    require_pagination: bool = True


class Validator(ABC):
    """Base class for a single, self-contained, read-only AST check."""

    name: str = "Validator"

    @abstractmethod
    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        """Inspect `ast` (never mutate it) and return any violations found."""
        raise NotImplementedError

    @staticmethod
    def _all_selects(ast: exp.Expression) -> List[exp.Select]:
        return list(ast.find_all(exp.Select))

    def _violation(
        self,
        severity: str,
        message: str,
        location: Optional[str] = None,
        suggestion: Optional[str] = None,
    ) -> Violation:
        return Violation(rule=self.name, severity=severity, message=message, location=location, suggestion=suggestion)


# ---------------------------------------------------------------------------
# SchemaValidator
# ---------------------------------------------------------------------------
class SchemaValidator(Validator):
    """Checks that every referenced table and column exists in the supplied schema."""

    name = "SchemaValidator"

    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        violations: List[Violation] = []
        cte_names = _cte_names(ast)

        for select in self._all_selects(ast):
            resolver = TableAliasResolver(select, context.schema)

            for table in TableAliasResolver._direct_tables(select):
                table_name = _table_name(table)
                if table_name.lower() in cte_names:
                    # Derived table from a WITH clause, not a physical
                    # table -- not something SchemaCatalog can know about.
                    continue
                if not context.schema.has_table(table_name):
                    violations.append(self._violation(
                        Severity.ERROR,
                        f"Unknown table '{table_name}' is not present in the provided schema.",
                        location=table.sql(),
                        suggestion=(
                            f"Remove '{table_name}' or replace it with one of the known tables: "
                            f"{context.schema.table_names()}."
                        ),
                    ))

            for column in select.find_all(exp.Column):
                if _owner_select(column) is not select:
                    continue
                if isinstance(column.this, exp.Star):
                    continue

                qualifier = _column_qualifier(column)
                col_name = _column_name(column)
                if qualifier:
                    real_table = resolver.resolve_table(qualifier)
                    if real_table is None:
                        violations.append(self._violation(
                            Severity.ERROR,
                            f"Column '{column.sql()}' references unknown table/alias '{qualifier}'.",
                            location=column.sql(),
                            suggestion=(
                                f"Use one of the table aliases actually declared in FROM/JOIN for this "
                                f"query: {sorted(resolver.alias_to_table.keys())}."
                            ),
                        ))
                        continue
                    if real_table.lower() in cte_names:
                        # We don't track a CTE's projected output columns,
                        # so we can't validate columns qualified by it
                        # without false positives; skip rather than guess.
                        continue
                    if not context.schema.has_column(real_table, col_name):
                        violations.append(self._violation(
                            Severity.ERROR,
                            f"Column '{col_name}' does not exist on table '{real_table}'.",
                            location=column.sql(),
                            suggestion=(
                                f"Replace '{col_name}' with one of the actual columns on '{real_table}': "
                                f"{sorted(context.schema.columns(real_table).keys())}."
                            ),
                        ))
                else:
                    candidates = [
                        t for t in resolver.scope_tables() if context.schema.has_column(t, col_name)
                    ]
                    if len(candidates) == 0:
                        violations.append(self._violation(
                            Severity.WARNING,
                            f"Unqualified column '{col_name}' could not be resolved against any "
                            f"table in scope; qualify it explicitly.",
                            location=column.sql(),
                            suggestion=(
                                f"Prefix '{col_name}' with the correct table alias, e.g. "
                                f"'<alias>.{col_name}'."
                            ),
                        ))
                    elif len(candidates) > 1:
                        violations.append(self._violation(
                            Severity.ERROR,
                            f"Unqualified column '{col_name}' is ambiguous across tables: {candidates}.",
                            location=column.sql(),
                            suggestion=(
                                f"Qualify '{col_name}' with the intended table alias to remove the "
                                f"ambiguity between: {candidates}."
                            ),
                        ))
        return violations


# ---------------------------------------------------------------------------
# JoinValidator
# ---------------------------------------------------------------------------
class JoinValidator(Validator):
    """Flags cartesian products (implicit/omitted join predicates) and excessive join fan-out."""

    name = "JoinValidator"

    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        violations: List[Violation] = []
        for select in self._all_selects(ast):
            from_ = _get_from_clause(select)
            from_tables: List[exp.Table] = []
            if from_ is not None:
                from_tables = [t for t in from_.find_all(exp.Table) if _owner_select(t) is select]
            joins = select.args.get("joins") or []

            if len(from_tables) > 1:
                violations.append(self._violation(
                    Severity.ERROR,
                    f"FROM clause lists {len(from_tables)} tables separated by commas without an "
                    f"explicit JOIN...ON predicate; this produces a cartesian product.",
                    location=select.sql()[:160],
                    suggestion=(
                        "Rewrite the comma-separated tables as explicit `JOIN ... ON <key> = <key>` "
                        "clauses connecting each table to a related table via its foreign key."
                    ),
                ))

            for join in joins:
                kind = (join.args.get("kind") or "").upper()
                side = (join.args.get("side") or "").upper()
                has_on = join.args.get("on") is not None
                has_using = bool(join.args.get("using"))
                label = " ".join(p for p in (side, kind, "JOIN") if p) or "JOIN"

                if kind == "CROSS":
                    violations.append(self._violation(
                        Severity.WARNING,
                        f"{label} detected; confirm a full cartesian product is intentional.",
                        location=join.sql()[:160],
                        suggestion=(
                            "If this was not intentional, replace CROSS JOIN with an INNER/LEFT JOIN "
                            "and add an ON predicate relating the two tables."
                        ),
                    ))
                    continue

                if not has_on and not has_using:
                    violations.append(self._violation(
                        Severity.ERROR,
                        f"{label} is missing an ON/USING predicate; this produces a cartesian product.",
                        location=join.sql()[:160],
                        suggestion="Add an `ON <left_table>.<key> = <right_table>.<key>` predicate to this join.",
                    ))

            total_tables = len(from_tables) + len(joins)
            if total_tables > context.max_joins:
                violations.append(self._violation(
                    Severity.WARNING,
                    f"Query references {total_tables} tables, exceeding the recommended maximum of "
                    f"{context.max_joins}; consider decomposing the query.",
                    location=select.sql()[:160],
                    suggestion="Split this query into smaller queries or a CTE-based pipeline with fewer joined tables each.",
                ))
        return violations


# ---------------------------------------------------------------------------
# AggregateValidator
# ---------------------------------------------------------------------------
class AggregateValidator(Validator):
    """Ensures correct use of aggregate functions relative to GROUP BY / SELECT projections."""

    name = "AggregateValidator"

    _AGGREGATE_TYPES = _safe_types(
        "Sum", "Avg", "Count", "Min", "Max",
        "Stddev", "StddevPop", "StddevSamp",
        "Variance", "VariancePop", "ArrayAgg", "GroupConcat", "Median",
    )

    @staticmethod
    def _is_windowed(node: exp.Expression) -> bool:
        """
        True if `node` (an aggregate-function node, e.g. Count/Sum/...) is
        actually being used as a window function -- i.e. it has an OVER
        clause, represented in SQLGlot as `exp.Window(this=<node>, ...)`.

        BUGFIX (false positive on analytic SQL): `COUNT(*) OVER (PARTITION
        BY ...)` is a per-row window function, not a GROUP BY aggregate --
        it does not require every other projected column to be aggregated
        or listed in GROUP BY, and does not require a GROUP BY clause to
        exist at all. The previous implementation matched the inner
        Count/Sum/etc. node the same way whether or not it was wrapped in
        a Window, so any query mixing a window aggregate with a plain
        column (extremely common, valid analytic SQL) was incorrectly
        flagged as "neither aggregated nor present in GROUP BY".
        """
        return isinstance(node.parent, exp.Window)

    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        violations: List[Violation] = []
        for select in self._all_selects(ast):
            group = select.args.get("group")
            group_exprs_sql = {g.sql().strip().lower() for g in (group.expressions if group else [])}
            has_aggregate = any(
                _owner_select(a) is select and not self._is_windowed(a)
                for a in select.find_all(self._AGGREGATE_TYPES)
            ) if self._AGGREGATE_TYPES else False

            if not has_aggregate and not group:
                continue

            for projection in select.expressions:
                target = projection.this if isinstance(projection, exp.Alias) else projection

                if isinstance(target, exp.Star):
                    violations.append(self._violation(
                        Severity.ERROR,
                        "SELECT * cannot be combined with GROUP BY / aggregate functions.",
                        location=projection.sql(),
                        suggestion="Replace SELECT * with the explicit list of grouped/aggregated columns you need.",
                    ))
                    continue

                # A window function (e.g. COUNT(*) OVER (...)) is valid on
                # its own right next to raw columns -- it computes per row
                # and imposes no GROUP BY requirement on the rest of the
                # projection list.
                if isinstance(target, exp.Window) or any(
                    _owner_select(w) is select for w in target.find_all(exp.Window)
                ):
                    continue

                is_aggregate_expr = isinstance(target, self._AGGREGATE_TYPES) or any(
                    _owner_select(a) is select and not self._is_windowed(a)
                    for a in target.find_all(self._AGGREGATE_TYPES)
                ) if self._AGGREGATE_TYPES else False
                if is_aggregate_expr:
                    continue

                if group and target.sql().strip().lower() in group_exprs_sql:
                    continue

                violations.append(self._violation(
                    Severity.ERROR,
                    f"Column expression '{target.sql()}' is neither aggregated nor present in GROUP BY.",
                    location=target.sql(),
                    suggestion=(
                        f"Either wrap '{target.sql()}' in an aggregate function (e.g. MAX(...)) or add it "
                        f"to the GROUP BY clause."
                    ),
                ))

            having = select.args.get("having")
            if having and not group and not has_aggregate:
                violations.append(self._violation(
                    Severity.WARNING,
                    "HAVING clause used without GROUP BY or aggregate functions.",
                    location=having.sql()[:160],
                    suggestion="Move this condition into the WHERE clause, or add a GROUP BY if aggregation was intended.",
                ))
        return violations


# ---------------------------------------------------------------------------
# SecurityValidator
# ---------------------------------------------------------------------------
class SecurityValidator(Validator):
    """Enforces read-only SELECT semantics and tenant-isolation requirements."""

    name = "SecurityValidator"

    _FORBIDDEN_TYPES = _safe_types(
        "Insert", "Update", "Delete", "Drop", "Create", "Alter",
        "Command", "Merge", "TruncateTable", "Grant",
    )

    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        violations: List[Violation] = []

        if not isinstance(ast, (exp.Select, exp.Union, exp.Except, exp.Intersect, exp.Subquery)):
            violations.append(self._violation(
                Severity.ERROR,
                f"Only SELECT statements are permitted; found statement of type '{type(ast).__name__}'.",
                suggestion="Regenerate this as a read-only SELECT query; INSERT/UPDATE/DELETE/DDL are not permitted.",
            ))
            return violations

        if self._FORBIDDEN_TYPES:
            for node in ast.find_all(self._FORBIDDEN_TYPES):
                violations.append(self._violation(
                    Severity.ERROR,
                    f"Disallowed statement type '{type(node).__name__}' found; only SELECT is permitted.",
                    location=node.sql()[:160],
                    suggestion="Remove this statement; only a single read-only SELECT query is permitted.",
                ))

        for select in self._all_selects(ast):
            for projection in select.expressions:
                target = projection.this if isinstance(projection, exp.Alias) else projection
                if isinstance(target, exp.Star) and context.forbid_select_star:
                    violations.append(self._violation(
                        Severity.WARNING,
                        "SELECT * exposes all columns, including potentially sensitive ones; "
                        "select explicit columns instead.",
                        location=projection.sql(),
                        suggestion="List only the specific columns actually needed instead of SELECT *.",
                    ))

        if context.tenant_column and context.tenant_value is not None:
            violations.extend(self._check_tenant_isolation(ast, context))
        return violations

    @staticmethod
    def _check_tenant_isolation(ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        """
        Every table in scope that carries the tenant column must be
        filtered on it BY ITS OWN ALIAS.

        BUGFIX (cross-tenant leak, undetected): the previous implementation
        treated the entire query as "filtered" the moment *any* column
        named `tenant_column` appeared anywhere in WHERE -- so in a join
        across two tenant-scoped tables (e.g. `customers` and `accounts`,
        both carrying `tenant_id`), a filter on `c.tenant_id` alone was
        enough to silence the check even though `accounts` (aliased `a`)
        had no tenant filter at all. That is exactly the cross-tenant
        read this validator exists to catch. The check is now performed
        per table alias: only an alias that is itself filtered on
        `tenant_column` counts as safe.
        """
        violations: List[Violation] = []
        for select in Validator._all_selects(ast):
            where = select.args.get("where")
            filtered_aliases: Set[str] = set()
            if where:
                for col in where.find_all(exp.Column):
                    if _column_name(col).lower() != context.tenant_column.lower():
                        continue
                    qualifier = _column_qualifier(col)
                    if qualifier:
                        filtered_aliases.add(qualifier.lower())

            unfiltered: List[str] = []
            for table in TableAliasResolver._direct_tables(select):
                real_table = _table_name(table)
                if not context.schema.has_column(real_table, context.tenant_column):
                    continue
                alias = (_table_alias(table) or real_table).lower()
                if alias not in filtered_aliases:
                    unfiltered.append(f"{real_table} (alias '{alias}')")

            if unfiltered:
                violations.append(Violation(
                    rule="SecurityValidator",
                    severity=Severity.ERROR,
                    message=(
                        f"Query touches tenant-scoped table(s) {unfiltered} that are not each "
                        f"filtered on '{context.tenant_column}' by their own alias; this is a "
                        f"cross-tenant data leak risk."
                    ),
                    location=select.sql()[:160],
                    suggestion=(
                        f"Add `AND <alias>.{context.tenant_column} = <current_tenant>` for every one "
                        f"of: {unfiltered}."
                    ),
                ))
        return violations


# ---------------------------------------------------------------------------
# PerformanceValidator
# ---------------------------------------------------------------------------
class PerformanceValidator(Validator):
    """Flags patterns likely to cause poor query performance at production scale."""

    name = "PerformanceValidator"

    def validate(self, ast: exp.Expression, context: ValidationContext) -> List[Violation]:
        violations: List[Violation] = []

        if isinstance(ast, (exp.Select, exp.Union, exp.Except, exp.Intersect)):
            has_limit = bool(ast.args.get("limit"))
            has_offset = bool(ast.args.get("offset"))
            has_fetch = bool(ast.args.get("fetch"))
            if context.require_pagination and not (has_limit or has_offset or has_fetch):
                violations.append(self._violation(
                    Severity.WARNING,
                    "Query has no LIMIT/FETCH clause; unbounded result sets can exhaust "
                    "application memory and network bandwidth.",
                    suggestion="Add `FETCH FIRST <n> ROWS ONLY` (or LIMIT <n>) to bound the result set.",
                ))

        for select in self._all_selects(ast):
            if not select.args.get("where") and not select.args.get("joins"):
                violations.append(self._violation(
                    Severity.WARNING,
                    "SELECT has no WHERE clause; this will perform a full table scan.",
                    location=select.sql()[:160],
                    suggestion="Add a WHERE clause that filters on an indexed/selective column.",
                ))

            order = select.args.get("order")
            if order and not (select.args.get("limit") or select.args.get("fetch")):
                violations.append(self._violation(
                    Severity.WARNING,
                    "ORDER BY without a row limit forces a full sort of the result set.",
                    location=order.sql()[:160],
                    suggestion="Add a LIMIT/FETCH FIRST clause alongside this ORDER BY.",
                ))

            if context.require_table_alias:
                for table in TableAliasResolver._direct_tables(select):
                    if not table.args.get("alias"):
                        violations.append(self._violation(
                            Severity.WARNING,
                            f"Table '{_table_name(table)}' is referenced without an alias; enterprise "
                            f"standard requires explicit table aliases.",
                            location=table.sql(),
                            suggestion=f"Add a short alias, e.g. `{_table_name(table)} AS <alias>`, and qualify its columns with it.",
                        ))
        return violations


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
class SQLValidator:
    """
    Stage 2 orchestrator. Runs a configurable set of `Validator` instances
    over the parsed AST and reports every violation found. This stage never
    mutates the AST and never rewrites SQL -- it only reports.

    Example
    -------
    >>> validator = SQLValidator(schema=selected_tables, tenant_column="tenant_id", tenant_value=42)
    >>> result = validator.validate(rewritten_sql)
    >>> if not result.is_valid:
    ...     print(result.summary())
    """

    DEFAULT_VALIDATOR_ORDER: List[Type[Validator]] = [
        SchemaValidator,
        JoinValidator,
        AggregateValidator,
        SecurityValidator,
        PerformanceValidator,
    ]

    def __init__(
        self,
        schema: Union[Sequence[Dict[str, Any]], SchemaCatalog],
        validators: Optional[List[Validator]] = None,
        require_table_alias: bool = True,
        max_joins: int = 6,
        tenant_column: Optional[str] = None,
        tenant_value: Optional[Any] = None,
        forbid_select_star: bool = True,
        require_pagination: bool = True,
    ):
        catalog = schema if isinstance(schema, SchemaCatalog) else SchemaCatalog(schema)
        self.context = ValidationContext(
            schema=catalog,
            require_table_alias=require_table_alias,
            max_joins=max_joins,
            tenant_column=tenant_column,
            tenant_value=tenant_value,
            forbid_select_star=forbid_select_star,
            require_pagination=require_pagination,
        )
        self.validators: List[Validator] = (
            validators if validators is not None else [cls() for cls in self.DEFAULT_VALIDATOR_ORDER]
        )

    def validate(self, sql: str, read_dialect: Optional[str] = None) -> ValidationResult:
        """
        Parse `sql` (must be a single SELECT statement) and run every
        configured validator over the AST. Never raises.
        """
        try:
            statements = [s for s in sqlglot.parse(sql, read=read_dialect) if s is not None]
        except Exception as exc:
            logger.warning("SQLValidator: failed to parse SQL. error=%s", exc)
            return ValidationResult(is_valid=False, violations=[], errors=[f"ParseError: {exc}"])

        if len(statements) == 0:
            return ValidationResult(is_valid=False, violations=[], errors=["Empty SQL statement."])

        if len(statements) > 1:
            return ValidationResult(
                is_valid=False,
                violations=[Violation(
                    rule="SecurityValidator",
                    severity=Severity.ERROR,
                    message=f"Multiple ({len(statements)}) SQL statements detected; only a single "
                            f"SELECT statement is permitted.",
                    suggestion="Remove all but one SELECT statement; do not stack multiple statements separated by ';'.",
                )],
                errors=[],
            )

        ast = statements[0]
        violations: List[Violation] = []
        errors: List[str] = []
        for validator in self.validators:
            try:
                violations.extend(validator.validate(ast, self.context))
            except Exception as exc:
                logger.warning("SQLValidator: validator %s raised. error=%s", validator.name, exc)
                errors.append(f"{validator.name}: {exc}")

        is_valid = not errors and not any(v.severity == Severity.ERROR for v in violations)
        return ValidationResult(is_valid=is_valid, violations=violations, errors=errors)


# ---------------------------------------------------------------------------
# Manual smoke test / usage example (chains Stage 1 -> Stage 2)
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    from sql_rewriter import SQLRewriter

    selected_tables = [
        {
            "table_name": "customers",
            "columns": [
                {"column_name": "id", "data_type": "INT"},
                {"column_name": "name", "data_type": "VARCHAR"},
                {"column_name": "email", "data_type": "VARCHAR"},
                {"column_name": "created_at", "data_type": "TIMESTAMP"},
            ],
        },
        {
            "table_name": "orders",
            "columns": [
                {"column_name": "order_id", "data_type": "INT"},
                {"column_name": "customer_id", "data_type": "INT"},
                {"column_name": "amount", "data_type": "DECIMAL"},
                {"column_name": "order_date", "data_type": "DATE"},
            ],
        },
    ]

    llm_sql = """
        SELECT customers.name, orders.amount
        FROM customers, orders
        WHERE customers.id = orders.customer_id
          AND customers.name = 'John Doe'
    """

    rewriter = SQLRewriter(schema=selected_tables, target_dialect="oracle")
    rewrite_result = rewriter.rewrite(llm_sql)

    validator = SQLValidator(schema=selected_tables)
    validation_result = validator.validate(rewrite_result.rewritten_sql)

    print("---- Rewritten SQL ----")
    print(rewrite_result.rewritten_sql)
    print("---- Validation ----")
    print(validation_result.summary())
    print("---- LLM correction feedback ----")
    print(validation_result.to_llm_feedback(rewrite_result.rewritten_sql) or "(no violations)")