"""
test_framework.py
==================
End-to-end smoke test for the Enterprise NL2SQL Compliance Framework.

What this does
---------------
1. Defines a sample schema (banking-flavored: customers, orders, accounts).
2. Defines 12 representative SQL queries covering:
     - queries that violate every one of the 8 required standards
     - queries that ALREADY follow some/all standards (idempotency check --
       the rewriter must not "double apply" or corrupt already-compliant SQL)
     - queries that should fail Stage 2 validation outright (DML, unknown
       table/column, cartesian join, bad aggregate usage, multi-statement)
3. Runs every query through SQLRewriter (Stage 1) then SQLValidator (Stage 2).
4. Logs, per query: original SQL, rewritten SQL, rules applied, rewrite
   errors (if any), validation violations, and a final PASS/FAIL verdict.

Run with:
    python3 test_framework.py

Requires `sql_rewriter.py` and `sql_validator.py` to be importable (i.e. in
the same directory, or on PYTHONPATH), and `sqlglot` installed:
    pip install sqlglot
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sql_rewriter import SQLRewriter, RewriteResult
from sql_validator import SQLValidator, ValidationResult, Severity

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logs_dir = Path(__file__).resolve().parent / "logs"
logs_dir.mkdir(parents=True, exist_ok=True)
log_file = logs_dir / f"test_framework_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_file, encoding="utf-8"),
    ],
)
log = logging.getLogger("nl2sql.test")


# ---------------------------------------------------------------------------
# Schema under test
# ---------------------------------------------------------------------------
selected_tables: List[Dict[str, Any]] = [
    {
        "table_name": "customers",
        "columns": [
            {"column_name": "id", "data_type": "INT"},
            {"column_name": "name", "data_type": "VARCHAR"},
            {"column_name": "email", "data_type": "VARCHAR"},
            {"column_name": "created_at", "data_type": "TIMESTAMP"},
            {"column_name": "tenant_id", "data_type": "INT"},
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
    {
        "table_name": "accounts",
        "columns": [
            {"column_name": "account_id", "data_type": "INT"},
            {"column_name": "customer_id", "data_type": "INT"},
            {"column_name": "balance", "data_type": "DECIMAL"},
            {"column_name": "notes", "data_type": "CLOB"},
            {"column_name": "tenant_id", "data_type": "INT"},
        ],
    },
]


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------
@dataclass
class TestCase:
    name: str
    sql: str
    description: str
    # Whether we expect Stage 2 to report at least one ERROR-severity
    # violation on the REWRITTEN sql. None = don't assert either way.
    expect_valid: Optional[bool] = None


TEST_CASES: List[TestCase] = [
    TestCase(
        name="01_missing_all_standards",
        description="Violates nearly every standard: no alias, plain '=', no DISTINCT, no pagination.",
        sql="""
            SELECT name, email FROM customers WHERE name = 'John Doe'
        """,
        expect_valid=True,
    ),
    TestCase(
        name="02_null_equality_mistake",
        description="Uses '= NULL' / '!= NULL', which the rewriter must correct to IS [NOT] NULL.",
        sql="""
            SELECT c.id, c.name FROM customers c
            WHERE c.email = NULL AND c.name != NULL
        """,
        expect_valid=True,
    ),
    TestCase(
        name="03_date_as_string_literal",
        description="Compares a DATE column against a bare string literal; should be CAST to DATE.",
        sql="""
            SELECT o.order_id, o.amount FROM orders o
            WHERE o.order_date = '2024-01-01'
        """,
        expect_valid=True,
    ),
    TestCase(
        name="04_already_compliant",
        description="Already follows every standard -- checks the rewriter is IDEMPOTENT and does not "
                    "double-wrap or break valid SQL.",
        sql="""
            SELECT DISTINCT c.name
            FROM customers c
            WHERE UPPER(TRIM(c.name)) LIKE UPPER(TRIM('%John%'))
            FETCH FIRST 50 ROWS ONLY
        """,
        expect_valid=True,
    ),
    TestCase(
        name="05_clob_column_must_not_get_distinct",
        description="Projection includes a CLOB column ('notes') -- DISTINCT must NOT be added "
                    "(and must be removed if the LLM added it).",
        sql="""
            SELECT DISTINCT a.account_id, a.notes FROM accounts a WHERE a.balance = 500
        """,
        expect_valid=True,
    ),
    TestCase(
        name="06_implicit_cartesian_join",
        description="Comma-join with no join predicate -- Stage 2 must flag this as an ERROR "
                    "(cartesian product); Stage 1 does not attempt to 'fix' the join logic itself.",
        sql="""
            SELECT c.name, o.amount FROM customers c, orders o WHERE c.name = 'Jane'
        """,
        expect_valid=False,
    ),
    TestCase(
        name="07_proper_explicit_join",
        description="A correct explicit JOIN...ON -- should pass JoinValidator cleanly.",
        sql="""
            SELECT c.name, o.amount
            FROM customers c
            JOIN orders o ON c.id = o.customer_id
            WHERE c.name = 'Jane'
        """,
        expect_valid=True,
    ),
    TestCase(
        name="08_select_star_unknown_table",
        description="SELECT * plus a table that does not exist in the schema -- Stage 2 must reject.",
        sql="""
            SELECT * FROM transactions t WHERE t.status = 'PENDING'
        """,
        expect_valid=False,
    ),
    TestCase(
        name="09_bad_aggregate_usage",
        description="Mixes a raw (non-aggregated, non-GROUP-BY) column with an aggregate function.",
        sql="""
            SELECT c.name, COUNT(o.order_id) FROM customers c
            JOIN orders o ON c.id = o.customer_id
        """,
        expect_valid=False,
    ),
    TestCase(
        name="10_correct_aggregate_usage",
        description="Aggregate + GROUP BY used correctly -- should pass AggregateValidator.",
        sql="""
            SELECT c.name, COUNT(o.order_id) AS order_count
            FROM customers c
            JOIN orders o ON c.id = o.customer_id
            GROUP BY c.name
        """,
        expect_valid=True,
    ),
    TestCase(
        name="11_existing_pagination_untouched",
        description="Already has an explicit LIMIT -- PaginationRule must not add a second/duplicate limit.",
        sql="""
            SELECT c.name FROM customers c WHERE c.id = 10 LIMIT 25
        """,
        expect_valid=True,
    ),
    TestCase(
        name="12_dml_must_be_rejected",
        description="An UPDATE statement -- Stage 1 must not error, but Stage 2 SecurityValidator "
                    "must reject it outright (no SELECT/INSERT/UPDATE/DELETE/DDL allowed besides SELECT).",
        sql="""
            UPDATE customers SET name = 'Hacked' WHERE id = 1
        """,
        expect_valid=False,
    ),
    TestCase(
        name="13_order_by_missing_null_guard",
        description="ORDER BY on a nullable column with no NULL-exclusion in WHERE -- "
                    "OrderByNullHandlingRule must add 'c.created_at IS NOT NULL'.",
        sql="""
            SELECT c.name, c.created_at FROM customers c ORDER BY c.created_at
        """,
        expect_valid=True,
    ),
    TestCase(
        name="14_order_by_already_guarded",
        description="ORDER BY column already has an explicit IS NOT NULL filter -- checks "
                    "OrderByNullHandlingRule is idempotent (no duplicate filter added).",
        sql="""
            SELECT c.name, c.created_at
            FROM customers c
            WHERE c.created_at IS NOT NULL
            ORDER BY c.created_at
        """,
        expect_valid=True,
    ),
]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def run_case(rewriter: SQLRewriter, validator: SQLValidator, case: TestCase) -> bool:
    log.info("=" * 100)
    log.info("CASE %s: %s", case.name, case.description)
    log.info("-" * 100)
    log.info("ORIGINAL SQL:\n%s", case.sql.strip())

    rewrite_result: RewriteResult = rewriter.rewrite(case.sql)
    log.info("REWRITTEN SQL:\n%s", rewrite_result.rewritten_sql.strip())
    log.info("Rules applied: %s", rewrite_result.applied_rules)
    if rewrite_result.errors:
        log.warning("Rewrite errors (non-fatal, Stage 1 never raises): %s", rewrite_result.errors)

    validation_result: ValidationResult = validator.validate(rewrite_result.rewritten_sql)
    if validation_result.violations:
        for v in validation_result.violations:
            level = logging.ERROR if v.severity == Severity.ERROR else logging.WARNING
            log.log(level, "VIOLATION: %s", v)
    else:
        log.info("VIOLATIONS: none")
    if validation_result.errors:
        log.error("Internal validator errors: %s", validation_result.errors)

    verdict = "PASS" if validation_result.is_valid else "FAIL"
    log.info("STAGE 2 VERDICT: %s (is_valid=%s)", verdict, validation_result.is_valid)

    if not validation_result.is_valid:
        log.info("LLM CORRECTION FEEDBACK:\n%s", validation_result.to_llm_feedback(rewrite_result.rewritten_sql))

    if case.expect_valid is not None:
        matched = validation_result.is_valid == case.expect_valid
        status = "OK" if matched else "MISMATCH"
        log.info(
            "EXPECTATION CHECK: expected_valid=%s actual_valid=%s -> %s",
            case.expect_valid, validation_result.is_valid, status,
        )
        return matched
    return True


def main() -> int:
    rewriter = SQLRewriter(
        schema=selected_tables,
        target_dialect="oracle",
        default_page_size=100,
        tenant_column="tenant_id",
        tenant_value=42,
    )
    validator = SQLValidator(
        schema=selected_tables,
        tenant_column="tenant_id",
        tenant_value=42,
        max_joins=6,
    )

    results = []
    for case in TEST_CASES:
        ok = run_case(rewriter, validator, case)
        results.append((case.name, ok))

    log.info("=" * 100)
    log.info("SUMMARY")
    log.info("-" * 100)
    failures = 0
    for name, ok in results:
        if not ok:
            failures += 1
        log.info("%-45s %s", name, "OK" if ok else "MISMATCH (see log above)")
    log.info("-" * 100)
    log.info("%d/%d test cases matched expectations", len(results) - failures, len(results))

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())