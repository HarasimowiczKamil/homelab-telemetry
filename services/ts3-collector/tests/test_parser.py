import pytest

from src.parser import (
    parse_clientlist_stats,
    parse_serverinfo,
    ts3_escape,
    ts3_unescape,
)


def test_ts3_escape_and_unescape_roundtrip():
    original = "Kanał | Główny / 1 \\ test"
    escaped = ts3_escape(original)
    assert escaped == "Kanał\\s\\p\\sGłówny\\s\\/\\s1\\s\\\\\\stest"
    assert ts3_unescape(escaped) == original


def test_parse_serverinfo_subtracts_query_clients():
    line = (
        "virtualserver_name=Chlew\\sTS3 virtualserver_clientsonline=7 "
        "virtualserver_queryclientsonline=2 virtualserver_maxclients=32"
    )
    snap = parse_serverinfo(line)
    assert snap.clients_online == 5
    assert snap.query_clients_online == 2


def test_parse_serverinfo_empty_server_only_query():
    line = "virtualserver_clientsonline=1 virtualserver_queryclientsonline=1"
    snap = parse_serverinfo(line)
    assert snap.clients_online == 0
    assert snap.query_clients_online == 1


def test_parse_serverinfo_missing_field_raises():
    with pytest.raises(ValueError):
        parse_serverinfo("virtualserver_name=NoCount")


def test_parse_clientlist_filters_query_and_counts_channels():
    line = (
        "clid=1 cid=10 client_database_id=5 client_nickname=Alice\\sK client_type=0|"
        "clid=2 cid=10 client_database_id=6 client_nickname=Bob client_type=0|"
        "clid=3 cid=22 client_database_id=7 client_nickname=Charlie client_type=0|"
        "clid=4 cid=1 client_database_id=1 client_nickname=serveradmin\\sfrom\\s10.1.0.5 client_type=1"
    )
    clients_count, channels_count = parse_clientlist_stats(line)
    assert clients_count == 3
    assert channels_count == 2


def test_parse_clientlist_only_query_returns_zero():
    line = "clid=1 cid=1 client_database_id=1 client_nickname=serveradmin client_type=1"
    clients_count, channels_count = parse_clientlist_stats(line)
    assert clients_count == 0
    assert channels_count == 0
