"""connect_args: the Postgres startup options each pooled connection opens with (statement timeout)."""

from app.repositories.session import connect_args


def test_a_timeout_is_sent_as_a_postgres_startup_option():
    assert connect_args(60_000) == {"options": "-c statement_timeout=60000"}


def test_zero_or_less_sends_nothing_so_postgres_keeps_no_limit():
    assert connect_args(0) == {}
    assert connect_args(-5) == {}
