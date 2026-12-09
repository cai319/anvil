"""@ 提及正文去重：显示名以 slug 开头时不能只剥掉 slug。"""
from __future__ import annotations

import sqlite3

from anvil.api.tasks import _strip_leading_mention, _strip_leading_mentions


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE roles (slug TEXT PRIMARY KEY, display_name TEXT)")
    conn.execute(
        "INSERT INTO roles (slug, display_name) VALUES (?, ?)",
        ("cindy", "Cindy · 规划助理"),
    )
    return conn


def test_strips_full_display_name_before_slug():
    conn = _conn()
    try:
        # 前端联想插入的是显示名，不是 slug；不能只剥掉 "Cindy" 留下 "· 规划助理"。
        assert _strip_leading_mention(
            conn, "@Cindy · 规划助理 继续规划", "cindy") == "继续规划"
        assert _strip_leading_mention(
            conn, "@Cindy · 规划助理：继续规划", "cindy") == "继续规划"
    finally:
        conn.close()


def test_strips_slug_and_punctuation():
    conn = _conn()
    try:
        assert _strip_leading_mention(conn, "@cindy 继续", "cindy") == "继续"
        assert _strip_leading_mention(conn, "@Cindy，继续", "cindy") == "继续"
    finally:
        conn.close()


def test_strips_leading_run_of_multiple_recipients():
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO roles (slug, display_name) VALUES (?, ?)",
            ("qa", "QA 角色"))
        assert _strip_leading_mentions(
            conn, "@cindy @qa: 请会签", ["cindy", "qa"]) == "请会签"
        # Display names participate, and repeated tokens are consumed.
        assert _strip_leading_mentions(
            conn, "@Cindy · 规划助理 @QA 角色，请会签",
            ["cindy", "qa"]) == "请会签"
        assert _strip_leading_mentions(
            conn, "@cindy @cindy：继续", ["cindy"]) == "继续"
    finally:
        conn.close()


def test_stops_at_token_that_is_not_a_recipient():
    conn = _conn()
    try:
        # Only a leading *run* is stripped; a non-recipient keeps the rest.
        assert _strip_leading_mentions(
            conn, "@cindy @other @cindy 继续", ["cindy"]) == "@other @cindy 继续"
    finally:
        conn.close()


def test_does_not_strip_slug_prefix_of_longer_word():
    conn = _conn()
    try:
        # "@cindyfoo" 不是一次 @cindy；保留原文，避免误删用户正文。
        assert _strip_leading_mention(conn, "@cindyfoo 继续", "cindy") == "@cindyfoo 继续"
    finally:
        conn.close()
