"""
sql_rewriter.py
================
Stage 1 of the Enterprise NL2SQL Compliance Framework: the **AST Rewriter**.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Type, Union

import sqlglot
from sqlglot import exp

__all__ = [
    "SchemaCatalog",
    "TableAliasResolver",
    "RewriteContext",
    "RewriteRule",
    "NullComparisonRule",
    "AliasRule",
    "OrderByNullHandlingRule",
    "DateCastingRule",
    "StringNormalizationRule",
    "TenantFilterRule",
    "DistinctRule",
    "PaginationRule",
    "VendorRewriteRule",
    "RewriteResult",
    "SQLRewriter",
    "LOB_TYPES",
    "STRING_TYPES",
    "DATE_TYPES",
    "_ident_text",
    "_table_name",
    "_table_alias",
    "_column_qualifier",
    "_column_name",
]

logger = logging.getLogger("nl2sql.rewriter")
logger.addHandler(logging.NullHandler())


def _safe_types(*names: str) -> Tuple[type, ...]:
    resolved: List[type] = []
    for name in names:
        candidate = getattr(exp, name, None)
        if isinstance(candidate, type):
            resolved.append(candidate)
    return tuple(resolved)


def _owner_select(node: exp.Expression) -> Optional[exp.Select]:
    parent = node.parent
    while parent is not None and not isinstance(parent, exp.Select):
        parent = parent.parent
    return parent


def _ident_text(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    inner = getattr(node, "this", None)
    if isinstance(inner, str):
        return inner
    return ""


def _table_name(table: exp.Table) -> str:
    return _ident_text(table.args.get("this"))


def _table_alias(table: exp.Table) -> str:
    alias_node = table.args.get("alias")
    if alias_node is None:
        return ""
    return _ident_text(alias_node.args.get("this"))


def _column_qualifier(column: exp.Column) -> str:
    return _ident_text(column.args.get("table"))


def _column_name(column: exp.Column) -> str:
    return _ident_text(column.args.get("this"))


LOB_TYPES: Set[str] = {"CLOB", "BLOB", "NCLOB", "BFILE", "LONG", "LONG RAW"}
STRING_TYPES: Set[str] = {
    "VARCHAR", "VARCHAR2", "CHAR", "NCHAR", "NVARCHAR", "NVARCHAR2", "TEXT", "STRING",
}
DATE_TYPES: Set[str] = {
    "DATE", "TIMESTAMP", "DATETIME", "TIMESTAMPTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ",
}

_LIKE_NODE_TYPES = _safe_types("Like", "ILike")


class SchemaCatalog:
    def __init__(self, tables: Sequence[Dict[str, Any]]):
        self._tables: Dict[str, Dict[str, str]] = {}
        self._raw_table_names: Dict[str, str] = {}
        for table in tables or []:
            table_name = str(table.get("table_name", "")).strip()
            if not table_name:
                continue
            key = table_name.lower()
            self._raw_table_names[key] = table_name
            columns: Dict[str, str] = {}
            for col in table.get("columns", []) or []:
                col_name = str(col.get("column_name", "")).strip()
                if not col_name:
                    continue
                data_type = str(col.get("data_type", "")).strip().upper()
                columns[col_name.lower()] = data_type
            self._tables[key] = columns

    def has_table(self, table_name: str) -> bool:
        return bool(table_name) and table_name.lower() in self._tables

    def table_names(self) -> List[str]:
        return list(self._raw_table_names.values())

    def canonical_table_name(self, table_name: str) -> Optional[str]:
        return self._raw_table_names.get(table_name.lower())

    def has_column(self, table_name: str, column_name: str) -> bool:
        cols = self._tables.get(table_name.lower())
        return bool(cols) and column_name.lower() in cols

    def get_column_type(self, table_name: str, column_name: str) -> Optional[str]:
        cols = self._tables.get(table_name.lower())
        if not cols:
            return None
        return cols.get(column_name.lower())

    def columns(self, table_name: str) -> Dict[str, str]:
        return dict(self._tables.get(table_name.lower(), {}))

    def find_tables_with_column(self, column_name: str) -> List[str]:
        found = []
        for key, cols in self._tables.items():
            if column_name.lower() in cols:
                found.append(self._raw_table_names[key])
        return found


class TableAliasResolver:
    def __init__(self, select: exp.Select, schema: SchemaCatalog):
        self.select = select
        self.schema = schema
        self.alias_to_table: Dict[str, str] = {}
        self._scope_tables: Set[str] = set()
        self._build()

    def _build(self) -> None:
        for table in self._direct_tables(self.select):
            real_name = _table_name(table)
            if not real_name:
                continue
            alias = _table_alias(table) or real_name
            self.alias_to_table[alias.lower()] = real_name
            self.alias_to_table[real_name.lower()] = real_name
            self._scope_tables.add(real_name)

    @staticmethod
    def _direct_tables(select: exp.Select) -> List[exp.Table]:
        tables: List[exp.Table] = []
        # NOTE: SQLGlot has stored the FROM clause under different
        # `Select.args` keys across versions -- "from" in older releases,
        # "from_" (trailing underscore) in newer ones (confirmed on
        # sqlglot==30.12.0). Checking only "from" silently returns None on
        # versions using "from_", which makes every table in the FROM
        # clause invisible to this resolver -- breaking alias resolution
        # for every query, including single-table ones with correct syntax.
        from_ = select.args.get("from") or select.args.get("from_")
        if from_ is not None:
            tables.extend(t for t in from_.find_all(exp.Table) if _owner_select(t) is select)
        for join in select.args.get("joins") or []:
            tables.extend(t for t in join.find_all(exp.Table) if _owner_select(t) is select)
        return tables

    def resolve_table(self, qualifier: Optional[str]) -> Optional[str]:
        if not qualifier:
            return None
        return self.alias_to_table.get(qualifier.lower())

    def resolve_column_type(self, column: exp.Column) -> Optional[str]:
        table_qualifier = _column_qualifier(column)
        col_name = _column_name(column)
        if table_qualifier:
            real_table = self.resolve_table(table_qualifier)
            if real_table:
                return self.schema.get_column_type(real_table, col_name)
            return None
        candidates = [t for t in self._scope_tables if self.schema.has_column(t, col_name)]
        if len(candidates) == 1:
            return self.schema.get_column_type(candidates[0], col_name)
        return None

    def scope_tables(self) -> Set[str]:
        return set(self._scope_tables)


@dataclass
class RewriteContext:
    schema: SchemaCatalog
    target_dialect: str = "oracle"
    default_page_size: int = 100
    tenant_column: Optional[str] = None
    tenant_value: Optional[Any] = None
    wildcard: str = "%"


class RewriteRule(ABC):
    name: str = "RewriteRule"

    @abstractmethod
    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        raise NotImplementedError

    @staticmethod
    def _all_selects(ast: exp.Expression) -> List[exp.Select]:
        return list(ast.find_all(exp.Select))


class NullComparisonRule(RewriteRule):
    name = "NullComparisonRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for node in list(ast.find_all((exp.EQ, exp.NEQ))):
            left, right = node.this, node.expression
            if not (isinstance(left, exp.Null) or isinstance(right, exp.Null)):
                continue
            operand = right if isinstance(left, exp.Null) else left
            is_node = exp.Is(this=operand.copy(), expression=exp.Null())
            replacement: exp.Expression = exp.Not(this=is_node) if isinstance(node, exp.NEQ) else is_node
            node.replace(replacement)
        return ast


class AliasRule(RewriteRule):
    name = "AliasRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for select in self._all_selects(ast):
            self._alias_select(select)
        return ast

    def _alias_select(self, select: exp.Select) -> None:
        tables = TableAliasResolver._direct_tables(select)
        if not tables:
            return

        used_aliases: Set[str] = {
            _table_alias(table).lower() for table in tables if _table_alias(table)
        }

        for table in tables:
            if _table_alias(table):
                continue
            original_ref = _table_name(table)
            new_alias = self._generate_alias(original_ref, used_aliases)
            used_aliases.add(new_alias.lower())
            table.set("alias", exp.TableAlias(this=exp.to_identifier(new_alias)))

            for column in select.find_all(exp.Column):
                if _owner_select(column) is not select:
                    continue
                qualifier = _column_qualifier(column)
                if not qualifier and len(tables) == 1:
                    column.set("table", exp.to_identifier(new_alias))
                elif qualifier and qualifier.lower() == original_ref.lower():
                    column.set("table", exp.to_identifier(new_alias))

    @staticmethod
    def _generate_alias(table_name: str, used: Set[str]) -> str:
        parts = table_name.replace("_", " ").replace("-", " ").split()
        base = "".join(p[0] for p in parts).lower() or table_name[:1].lower() or "t"
        candidate = base
        i = 1
        while candidate in used:
            i += 1
            candidate = f"{base}{i}"
        return candidate


class OrderByNullHandlingRule(RewriteRule):
    name = "OrderByNullHandlingRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for select in self._all_selects(ast):
            order = select.args.get("order")
            if not order:
                continue
            for ordered in order.expressions:
                target = ordered.this if isinstance(ordered, exp.Ordered) else ordered
                if not isinstance(target, exp.Column):
                    continue
                if _owner_select(target) is not select:
                    continue
                if self._already_not_null_filtered(select, target):
                    continue
                condition = exp.Not(this=exp.Is(this=target.copy(), expression=exp.Null()))
                select.where(condition, copy=False)
        return ast

    @staticmethod
    def _already_not_null_filtered(select: exp.Select, column: exp.Column) -> bool:
        where = select.args.get("where")
        if not where:
            return False
        for not_node in where.find_all(exp.Not):
            inner = not_node.this
            if not (isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null)):
                continue
            col = inner.this
            if (
                isinstance(col, exp.Column)
                and _column_name(col).lower() == _column_name(column).lower()
                and _column_qualifier(col).lower() == _column_qualifier(column).lower()
            ):
                return True
        return False


class DateCastingRule(RewriteRule):
    name = "DateCastingRule"
    _COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for select in self._all_selects(ast):
            resolver = TableAliasResolver(select, context.schema)
            self._rewrite_comparisons(select, resolver)
            self._rewrite_between(select, resolver)
        return ast

    @staticmethod
    def _is_date_type(dtype: Optional[str]) -> bool:
        return bool(dtype) and dtype.upper() in DATE_TYPES

    @staticmethod
    def _already_cast_to_date(node: exp.Expression) -> bool:
        if not isinstance(node, exp.Cast):
            return False
        to = node.args.get("to")
        type_token = getattr(to, "this", None)
        type_name = getattr(type_token, "name", str(type_token))
        return str(type_name).upper() in DATE_TYPES

    @staticmethod
    def _wrap(node: exp.Expression) -> exp.Expression:
        return exp.Cast(this=node.copy(), to=exp.DataType.build("DATE"))

    def _rewrite_comparisons(self, select: exp.Select, resolver: TableAliasResolver) -> None:
        for node in list(select.find_all(self._COMPARISONS)):
            if _owner_select(node) is not select:
                continue
            left, right = node.this, node.expression
            if self._already_cast_to_date(left) or self._already_cast_to_date(right):
                continue
            left_is_date = isinstance(left, exp.Column) and self._is_date_type(resolver.resolve_column_type(left))
            right_is_date = isinstance(right, exp.Column) and self._is_date_type(resolver.resolve_column_type(right))
            if not (left_is_date or right_is_date):
                continue
            if isinstance(left, exp.Null) or isinstance(right, exp.Null):
                continue
            node.set("this", self._wrap(left))
            node.set("expression", self._wrap(right))

    def _rewrite_between(self, select: exp.Select, resolver: TableAliasResolver) -> None:
        for node in list(select.find_all(exp.Between)):
            if _owner_select(node) is not select:
                continue
            target = node.this
            if not (isinstance(target, exp.Column) and self._is_date_type(resolver.resolve_column_type(target))):
                continue
            if not self._already_cast_to_date(target):
                node.set("this", self._wrap(target))
            low, high = node.args.get("low"), node.args.get("high")
            if low is not None and not self._already_cast_to_date(low):
                node.set("low", self._wrap(low))
            if high is not None and not self._already_cast_to_date(high):
                node.set("high", self._wrap(high))


class StringNormalizationRule(RewriteRule):
    name = "StringNormalizationRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for select in self._all_selects(ast):
            resolver = TableAliasResolver(select, context.schema)
            for node in list(select.find_all((exp.EQ, exp.NEQ))):
                if _owner_select(node) is not select:
                    continue
                self._maybe_rewrite(node, resolver, context)
        return ast

    @staticmethod
    def _is_string_operand(node: exp.Expression, resolver: TableAliasResolver) -> bool:
        if isinstance(node, exp.Column):
            dtype = resolver.resolve_column_type(node)
            return bool(dtype) and dtype.upper() in STRING_TYPES
        return isinstance(node, exp.Literal) and node.is_string

    @staticmethod
    def _is_non_string_operand(node: exp.Expression, resolver: TableAliasResolver) -> bool:
        if isinstance(node, exp.Column):
            dtype = resolver.resolve_column_type(node)
            return bool(dtype) and dtype.upper() not in STRING_TYPES
        return isinstance(node, exp.Literal) and not node.is_string

    def _maybe_rewrite(self, node: exp.Expression, resolver: TableAliasResolver, context: RewriteContext) -> None:
        left, right = node.this, node.expression
        if isinstance(left, exp.Null) or isinstance(right, exp.Null):
            return
        if _LIKE_NODE_TYPES and isinstance(node, _LIKE_NODE_TYPES):
            return
        if self._is_non_string_operand(left, resolver) or self._is_non_string_operand(right, resolver):
            return
        if not (self._is_string_operand(left, resolver) or self._is_string_operand(right, resolver)):
            return

        new_left = self._normalize(left, context, is_pattern=False)
        new_right = self._normalize(right, context, is_pattern=True)
        like_node = exp.Like(this=new_left, expression=new_right)
        replacement: exp.Expression = exp.Not(this=like_node) if isinstance(node, exp.NEQ) else like_node
        node.replace(replacement)

    @staticmethod
    def _normalize(node: exp.Expression, context: RewriteContext, is_pattern: bool) -> exp.Expression:
        operand = node.copy()
        if is_pattern and isinstance(operand, exp.Literal) and operand.is_string:
            value = operand.this
            wc = context.wildcard
            if not value.startswith(wc):
                value = f"{wc}{value}"
            if not value.endswith(wc):
                value = f"{value}{wc}"
            operand = exp.Literal.string(value)
        return exp.Upper(this=exp.Trim(this=operand))


class TenantFilterRule(RewriteRule):
    name = "TenantFilterRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        if not context.tenant_column or context.tenant_value is None:
            return ast
        for select in self._all_selects(ast):
            resolver = TableAliasResolver(select, context.schema)
            for real_table in resolver.scope_tables():
                if not context.schema.has_column(real_table, context.tenant_column):
                    continue
                alias = self._alias_for_table(select, real_table)
                if self._already_filtered(select, context.tenant_column):
                    continue
                col = exp.column(context.tenant_column, table=alias)
                value = context.tenant_value
                literal = (
                    exp.Literal.number(value)
                    if isinstance(value, (int, float)) and not isinstance(value, bool)
                    else exp.Literal.string(str(value))
                )
                select.where(exp.EQ(this=col, expression=literal), copy=False)
        return ast

    @staticmethod
    def _alias_for_table(select: exp.Select, real_table: str) -> str:
        for table in TableAliasResolver._direct_tables(select):
            if _table_name(table).lower() == real_table.lower():
                return _table_alias(table) or real_table
        return real_table

    @staticmethod
    def _already_filtered(select: exp.Select, column_name: str) -> bool:
        where = select.args.get("where")
        if not where:
            return False
        return any(_column_name(col).lower() == column_name.lower() for col in where.find_all(exp.Column))


class DistinctRule(RewriteRule):
    name = "DistinctRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        for select in self._all_selects(ast):
            if self._has_lob_projection(select, context.schema):
                select.set("distinct", None)
            elif not select.args.get("distinct"):
                select.set("distinct", exp.Distinct())
        return ast

    @staticmethod
    def _has_lob_projection(select: exp.Select, schema: SchemaCatalog) -> bool:
        resolver = TableAliasResolver(select, schema)
        for projection in select.expressions:
            target = projection.this if isinstance(projection, exp.Alias) else projection
            if isinstance(target, exp.Star):
                for table in resolver.scope_tables():
                    if any(t.upper() in LOB_TYPES for t in schema.columns(table).values()):
                        return True
                continue
            for column in target.find_all(exp.Column):
                dtype = resolver.resolve_column_type(column)
                if dtype and dtype.upper() in LOB_TYPES:
                    return True
        return False


class PaginationRule(RewriteRule):
    name = "PaginationRule"

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        root = ast
        if isinstance(root, (exp.Select, exp.Union, exp.Except, exp.Intersect)):
            has_limit = bool(root.args.get("limit"))
            has_offset = bool(root.args.get("offset"))
            has_fetch = bool(root.args.get("fetch"))
            if not (has_limit or has_offset or has_fetch):
                root.set("limit", exp.Limit(expression=exp.Literal.number(context.default_page_size)))
        return ast


class VendorRewriteRule(RewriteRule):
    name = "VendorRewriteRule"

    _FUNCTION_MAP: Dict[str, Dict[str, str]] = {
        "oracle": {"IFNULL": "NVL"},
    }

    def apply(self, ast: exp.Expression, context: RewriteContext) -> exp.Expression:
        mapping = self._FUNCTION_MAP.get(context.target_dialect.lower())
        if not mapping:
            return ast
        for func in list(ast.find_all(exp.Anonymous)):
            upper_name = (func.this or "").upper()
            mapped = mapping.get(upper_name)
            if mapped:
                func.set("this", mapped)
        return ast


@dataclass
class RewriteResult:
    original_sql: str
    rewritten_sql: str
    ast: Optional[exp.Expression]
    applied_rules: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.ast is not None


class SQLRewriter:
    DEFAULT_RULE_ORDER: List[Type[RewriteRule]] = [
        NullComparisonRule,
        AliasRule,
        OrderByNullHandlingRule,
        DateCastingRule,
        StringNormalizationRule,
        TenantFilterRule,
        DistinctRule,
        PaginationRule,
        VendorRewriteRule,
    ]

    def __init__(
        self,
        schema: Union[Sequence[Dict[str, Any]], SchemaCatalog],
        target_dialect: str = "oracle",
        default_page_size: int = 100,
        tenant_column: Optional[str] = None,
        tenant_value: Optional[Any] = None,
        rules: Optional[List[RewriteRule]] = None,
    ):
        catalog = schema if isinstance(schema, SchemaCatalog) else SchemaCatalog(schema)
        self.context = RewriteContext(
            schema=catalog,
            target_dialect=target_dialect,
            default_page_size=default_page_size,
            tenant_column=tenant_column,
            tenant_value=tenant_value,
        )
        self.rules: List[RewriteRule] = (
            rules if rules is not None else [cls() for cls in self.DEFAULT_RULE_ORDER]
        )

    def rewrite(self, sql: str, read_dialect: Optional[str] = None) -> RewriteResult:
        try:
            ast = sqlglot.parse_one(sql, read=read_dialect)
        except Exception as exc:
            logger.warning("SQLRewriter: failed to parse SQL, returning original. error=%s", exc)
            return RewriteResult(original_sql=sql, rewritten_sql=sql, ast=None, errors=[f"ParseError: {exc}"])

        if ast is None:
            return RewriteResult(original_sql=sql, rewritten_sql=sql, ast=None, errors=["Empty SQL statement."])

        applied: List[str] = []
        errors: List[str] = []
        for rule in self.rules:
            try:
                ast = rule.apply(ast, self.context)
                applied.append(rule.name)
            except Exception as exc:
                logger.warning("SQLRewriter: rule %s failed, skipping. error=%s", rule.name, exc)
                errors.append(f"{rule.name}: {exc}")

        try:
            rewritten_sql = ast.sql(dialect=self.context.target_dialect, pretty=True)
        except Exception as exc:
            logger.warning("SQLRewriter: rendering failed, falling back to original SQL. error=%s", exc)
            errors.append(f"RenderError: {exc}")
            rewritten_sql = sql

        return RewriteResult(
            original_sql=sql,
            rewritten_sql=rewritten_sql,
            ast=ast,
            applied_rules=applied,
            errors=errors,
        )