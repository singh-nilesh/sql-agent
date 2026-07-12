from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sql_rewriter import SQLRewriter, RewriteResult
from sql_validator import SQLValidator, ValidationResult, Severity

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

selected_tables: List[Dict[str, Any]] = [
    {
        "table_name": "customers",
        "columns": [
            {"column_name": "id", "data_type": "INT"},
            {"column_name": "name", "data_type": "VARCHAR"},
            {"column_name": "email", "data_type": "VARCHAR"},
            {"column_name": "created_at", "data_type": "TIMESTAMP"},
            {"column_name": "tenant_id", "data_type": "INT"},
            # Intentionally a VARCHAR that *looks* like a date column, to probe
            # whether DateCastingRule keys off the actual schema data_type or
            # just pattern-matches the literal being compared against.
            {"column_name": "signup_date_str", "data_type": "VARCHAR"},
        ],
    },
    {
        "table_name": "orders",
        "columns": [
            {"column_name": "order_id", "data_type": "INT"},
            {"column_name": "customer_id", "data_type": "INT"},
            {"column_name": "amount", "data_type": "DECIMAL"},
            {"column_name": "order_date", "data_type": "DATE"},
            # Plain text status column for "ordinary VARCHAR comparison" cases.
            {"column_name": "status", "data_type": "VARCHAR"},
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


@dataclass
class TestCase:
    name: str
    sql: str
    description: str
    expect_valid: Optional[bool] = None
    # Substring that must NOT appear in the rewritten SQL. Used for
    # regression cases where the bug produced text we can assert against
    # directly (e.g. an invalid CAST), independent of Stage 2's verdict.
    expect_rewritten_not_contains: Optional[str] = None
    # Substrings that MUST all appear in the rewritten SQL.
    expect_rewritten_contains: Optional[List[str]] = None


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
        expect_rewritten_contains=["CAST(o.order_date AS DATE)", "CAST('2024-01-01' AS DATE)"],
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

    # ------------------------------------------------------------------
    # Regression cases for the confirmed bug fixes.
    # ------------------------------------------------------------------
    TestCase(
        name="15_cross_tenant_join_leak_fixed",
        description="REGRESSION for the cross-tenant leak bug: joins two tables ('customers' and "
                     "'accounts') that BOTH carry tenant_id. Before the fix, TenantFilterRule/"
                     "SecurityValidator treated the query as tenant-safe once ANY alias had a "
                     "tenant_id filter, silently leaving the second table unfiltered. After the "
                     "fix, both aliases must independently carry the filter.",
        sql="""
            SELECT c.name, a.balance
            FROM customers c
            JOIN accounts a ON c.id = a.customer_id
            WHERE c.name = 'Jane'
        """,
        expect_valid=True,
        expect_rewritten_contains=["c.tenant_id = 42", "a.tenant_id = 42"],
    ),
    TestCase(
        name="16_window_function_not_a_false_positive",
        description="REGRESSION for the AggregateValidator false positive: COUNT(*) OVER (...) is a "
                     "window function, not a GROUP BY aggregate. Mixing it with a raw column is "
                     "valid analytic SQL and must not be flagged as 'neither aggregated nor in "
                     "GROUP BY'.",
        sql="""
            SELECT c.name, COUNT(o.order_id) OVER (PARTITION BY c.name) AS running_order_count
            FROM customers c
            JOIN orders o ON c.id = o.customer_id
        """,
        expect_valid=True,
    ),
    TestCase(
        name="17_date_column_vs_integer_literal_not_cast",
        description="REGRESSION for the invalid-CAST bug: comparing a DATE column to a bare INTEGER "
                     "literal (20240101) must NOT wrap the integer in CAST(...AS DATE) -- Oracle has "
                     "no direct NUMBER->DATE cast, so that would be guaranteed to fail at runtime. "
                     "Only the column side (and any string-literal side) gets cast.",
        sql="""
            SELECT o.order_id FROM orders o WHERE o.order_date = 20240101
        """,
        expect_valid=True,
        expect_rewritten_contains=["CAST(o.order_date AS DATE)"],
        expect_rewritten_not_contains="CAST(20240101 AS DATE)",
    ),
    TestCase(
        name="18_cte_reference_recognized",
        description="REGRESSION: a WITH-clause (CTE) name referenced in the outer FROM must not be "
                     "flagged by SchemaValidator as an 'unknown table' the way a genuinely unknown "
                     "table would be.",
        sql="""
            WITH recent_orders AS (
                SELECT order_id, customer_id, amount FROM orders WHERE amount > 100
            )
            SELECT c.name, ro.amount
            FROM customers c
            JOIN recent_orders ro ON c.id = ro.customer_id
        """,
        expect_valid=True,
    ),

    # ------------------------------------------------------------------
    # Type & schema anomaly cases.
    #
    # These probe whether the rewriter/validator actually consult the
    # schema's declared data_type before making a decision, or whether
    # they're pattern-matching on the literal / column name shape instead.
    # Several are deliberately adversarial: a VARCHAR column that LOOKS
    # like a date, a numeric column compared to a quoted string, columns
    # that exist in the schema but not on the table being referenced, etc.
    # Where the "correct" behavior is genuinely ambiguous (e.g. should an
    # invalid LLM-authored CAST be silently stripped, or hard-flagged?)
    # the case is marked DISCOVERY and only asserts the one thing that
    # must never happen, rather than a single expect_valid verdict.
    # ------------------------------------------------------------------
    TestCase(
        name="19_varchar_date_lookalike_not_cast_to_date",
        description="'signup_date_str' is declared VARCHAR in the schema even though it holds "
                     "date-shaped text ('2024-01-01'). DateCastingRule must key off the schema's "
                     "declared data_type, not the shape of the literal being compared -- so neither "
                     "side should be wrapped in CAST(...AS DATE).",
        sql="""
            SELECT c.id, c.signup_date_str FROM customers c
            WHERE c.signup_date_str = '2024-01-01'
        """,
        expect_valid=True,
        expect_rewritten_not_contains="AS DATE)",
    ),
    TestCase(
        name="20_llm_invalid_cast_on_varchar_must_be_stripped_or_flagged",
        description="DISCOVERY: simulates an LLM that incorrectly wrapped a VARCHAR column in "
                     "CAST(...AS DATE). Once Stage 1 looks up 'signup_date_str' and sees it isn't a "
                     "DATE column, it should either strip the bogus cast back to a plain comparison, "
                     "or leave it and let Stage 2 flag it as an ERROR. Either resolution is acceptable; "
                     "silently passing the invalid cast through as 'valid' is not.",
        sql="""
            SELECT c.id FROM customers c
            WHERE CAST(c.signup_date_str AS DATE) = CAST('2024-01-01' AS DATE)
        """,
        expect_rewritten_not_contains="CAST(c.signup_date_str AS DATE)",
    ),
    TestCase(
        name="21_ordinary_varchar_equality_normalizes_like_any_other_text",
        description="A vanilla VARCHAR column ('status') with no date-like shape -- should go through "
                     "the normal StringNormalizationRule path (UPPER/TRIM + LIKE) exactly like 'name' "
                     "did in case 01. Confirms adding a text column with a schema-driven type check "
                     "doesn't accidentally break the ordinary string-comparison path.",
        sql="""
            SELECT o.order_id, o.status FROM orders o WHERE o.status = 'PENDING'
        """,
        expect_valid=True,
        expect_rewritten_contains=["UPPER(TRIM(o.status))"],
    ),
    TestCase(
        name="22_varchar_like_wildcard_idempotent",
        description="Already-normalized VARCHAR LIKE comparison on 'status' -- StringNormalizationRule "
                     "must be idempotent here too (same guarantee already covered for DISTINCT/"
                     "pagination in case 04), i.e. it must not re-wrap an already UPPER(TRIM(...))'d "
                     "expression a second time.",
        sql="""
            SELECT o.order_id FROM orders o
            WHERE UPPER(TRIM(o.status)) LIKE UPPER(TRIM('%pending%'))
        """,
        expect_valid=True,
    ),
    TestCase(
        name="23_numeric_column_compared_to_quoted_string",
        description="Mirror image of case 17: 'id' is INT but is compared to a quoted string literal "
                     "'5'. A numeric column must never be routed through the string-normalization "
                     "path (UPPER/TRIM are meaningless -- and in Oracle, invalid -- on a NUMBER), and "
                     "must not be CAST to DATE just because the comparison used a string literal.",
        sql="""
            SELECT c.id FROM customers c WHERE c.id = '5'
        """,
        expect_rewritten_not_contains="UPPER(TRIM(c.id))",
    ),
    TestCase(
        name="24_decimal_column_compared_to_date_shaped_string",
        description="'amount' is DECIMAL, but the literal it's compared against happens to look like "
                     "a date. DateCastingRule must check the COLUMN's declared type before adding a "
                     "CAST(...AS DATE) -- it must not fire just because the literal shape matches a "
                     "date pattern.",
        sql="""
            SELECT o.order_id FROM orders o WHERE o.amount = '2024-01-01'
        """,
        expect_rewritten_not_contains="CAST(o.amount AS DATE)",
    ),
    TestCase(
        name="25_ambiguous_unqualified_column_across_join",
        description="'customer_id' exists on BOTH 'orders' and 'accounts' and is referenced "
                     "unqualified in the SELECT list after joining them. SchemaValidator should "
                     "flag this as ambiguous rather than silently resolving it to whichever table "
                     "it checks first, and AliasRule in Stage 1 should not guess a qualifier.",
        sql="""
            SELECT customer_id FROM orders o JOIN accounts a ON o.customer_id = a.customer_id
        """,
        expect_valid=False,
    ),
    TestCase(
        name="26_unknown_column_typo_on_known_table",
        description="'emial' is a typo of 'email' on a table that IS in the schema (unlike case 08, "
                     "where the whole table was unknown). Checks that SchemaValidator's "
                     "unknown-column path also fires for typos on a valid table, not only for "
                     "columns on tables that don't exist at all.",
        sql="""
            SELECT c.emial FROM customers c
        """,
        expect_valid=False,
    ),
    TestCase(
        name="27_duplicate_alias_across_different_tables",
        description="The alias 'c' is reused for two different tables ('customers' and 'accounts') "
                     "in the same FROM clause. This collision makes every 'c.column' reference "
                     "downstream ambiguous; the framework should reject the query outright instead "
                     "of silently resolving 'c' to whichever table was registered last.",
        sql="""
            SELECT c.name FROM customers c JOIN accounts c ON c.id = c.customer_id
        """,
        expect_valid=False,
    ),
    TestCase(
        name="28_column_exists_on_different_table_in_same_query",
        description="'email' is a real column in the schema, but only on 'customers' -- not on "
                     "'accounts'. SchemaValidator must catch that the column doesn't belong to the "
                     "table its alias actually points to, rather than passing it just because "
                     "'email' exists SOMEWHERE in the schema.",
        sql="""
            SELECT a.email FROM accounts a WHERE a.balance > 100
        """,
        expect_valid=False,
    ),
    TestCase(
        name="29_case_insensitive_table_name_reference",
        description="Table and alias are referenced with different casing than the schema's stored "
                     "lowercase name ('Customers C' vs 'customers'). SQL identifiers are ordinarily "
                     "case-insensitive, so SchemaValidator should resolve this correctly instead of "
                     "flagging 'Customers' as an unknown table.",
        sql="""
            SELECT C.name FROM Customers C WHERE C.id = 1
        """,
        expect_valid=True,
    ),
    TestCase(
        name="30_clob_column_used_in_where_equality",
        description="Mirrors case 05 (CLOB must not get DISTINCT) but for the WHERE clause: Oracle "
                     "does not support a direct '=' comparison on a CLOB column. The framework should "
                     "either rewrite this into a CLOB-safe comparison or flag it as an ERROR -- at "
                     "minimum it must not blindly route a CLOB through the UPPER/TRIM string-"
                     "normalization path, which is also invalid on CLOB in Oracle.",
        sql="""
            SELECT a.account_id FROM accounts a WHERE a.notes = 'follow up'
        """,
        expect_rewritten_not_contains="UPPER(TRIM(a.notes))",
    ),
]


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

    matched = True

    if case.expect_valid is not None:
        this_matched = validation_result.is_valid == case.expect_valid
        matched = matched and this_matched
        status = "OK" if this_matched else "MISMATCH"
        log.info(
            "EXPECTATION CHECK (is_valid): expected_valid=%s actual_valid=%s -> %s",
            case.expect_valid, validation_result.is_valid, status,
        )

    if case.expect_rewritten_not_contains is not None:
        forbidden = case.expect_rewritten_not_contains
        this_matched = forbidden not in rewrite_result.rewritten_sql
        matched = matched and this_matched
        status = "OK" if this_matched else "MISMATCH"
        log.info(
            "EXPECTATION CHECK (must NOT contain %r): -> %s", forbidden, status,
        )

    if case.expect_rewritten_contains:
        for required in case.expect_rewritten_contains:
            this_matched = required in rewrite_result.rewritten_sql
            matched = matched and this_matched
            status = "OK" if this_matched else "MISMATCH"
            log.info(
                "EXPECTATION CHECK (must contain %r): -> %s", required, status,
            )

    return matched


def main() -> int:
    rewriter = SQLRewriter(
        schema=selected_tables,
        target_dialect="oracle",
        default_page_size=100,
    )
    validator = SQLValidator(
        schema=selected_tables,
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