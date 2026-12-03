"""Trích xuất các vị từ SQL từ log PostgreSQL bằng SQLGlot."""

import argparse
import re
from collections.abc import Iterator
from pathlib import Path

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError, TokenError


CONDITION_KEYWORD = re.compile(r"\b(?:WHERE|HAVING|ON)\b", re.IGNORECASE)
COMPACT_PARAMETER = re.compile(
    r"""
    [eE]'(?:\\.|''|[^'\\])*'
    | '(?:''|[^'])*'
    | "(?:""|[^"])*"
    | (?P<dollar_quote>\$(?:[^\W\d]\w*)?\$).*?(?P=dollar_quote)
    | --[^\r\n]*
    | /\*.*?\*/
    | (?P<parameter_comma>,(?=\$[0-9]))
    """,
    re.VERBOSE | re.DOTALL,
)


def _parse_query(query: str) -> list[exp.Expr | None]:
    try:
        return parse(query, read="postgres")
    except TokenError:
        # SQLGlot có thể nhầm tham số PostgreSQL viết sát nhau với chuỗi phân cách bằng dấu đô la.
        spaced_query = COMPACT_PARAMETER.sub(
            lambda token: ", " if token["parameter_comma"] else token[0],
            query,
        )
        if spaced_query == query:
            raise
        return parse(spaced_query, read="postgres")


def _split_condition(condition: exp.Expr) -> Iterator[exp.Expr]:
    if isinstance(condition, exp.Paren):
        yield from _split_condition(condition.this)
    elif isinstance(condition, (exp.And, exp.Or)):
        yield from _split_condition(condition.this)
        yield from _split_condition(condition.expression)
    else:
        yield condition


def extract_terms(queries: list[str]) -> list[str]:
    """Lấy các vị từ khác nhau từ WHERE, JOIN ON và HAVING theo thứ tự gặp."""
    terms: dict[str, None] = {}
    for query in dict.fromkeys(queries):
        if not CONDITION_KEYWORD.search(query):
            continue

        for statement in _parse_query(query):
            if statement is None:
                continue
            for clause in statement.find_all(exp.Where, exp.Join, exp.Having, bfs=False):
                condition = clause.args.get("on") if isinstance(clause, exp.Join) else clause.this
                if condition is not None:
                    for term in _split_condition(condition):
                        terms[term.sql(dialect="postgres", comments=False)] = None
    return list(terms)


def main() -> None:
    if __package__:
        from .parser import parse_postgres_log
    else:
        from parser import parse_postgres_log

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("log_path", type=Path, nargs="?", help="Đường dẫn đến postgres.log")
    args = cli.parse_args()

    try:
        terms = extract_terms(parse_postgres_log(args.log_path))
    except (OSError, UnicodeError, SqlglotError) as error:
        cli.exit(1, f"Không trích xuất được vị từ: {error}\n")

    for term in terms:
        print(term)


if __name__ == "__main__":
    main()
