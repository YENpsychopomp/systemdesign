from app.textutil import chunk_text, extract_json, normalize_tasks, parse_corrections, str_list, to_tw, valid_date


def test_to_tw_converts_and_fixes_known_mistake():
    out = to_tw("用户权限和软件")
    assert "權限" in out and "許可權" not in out


def test_chunk_text_respects_limit_and_keeps_all_text():
    text = "第一句。" * 300 + "沒有標點" * 200
    chunks = chunk_text(text, 500)
    assert all(len(c) <= 500 for c in chunks)
    assert "".join(chunks) == text


def test_extract_json_tolerates_code_fence_and_trailing_comma():
    assert extract_json('好的：\n```json\n{"a": [1, 2,],}\n```') == {"a": [1, 2]}
    assert extract_json('[{"from":"甲","to":"乙"}]', "array") == [{"from": "甲", "to": "乙"}]
    assert extract_json("不是 JSON") is None


def test_valid_date():
    assert valid_date("2026/12/8") == "2026-12-08"
    assert valid_date("2026-02-30") is None
    assert valid_date("下禮拜三") is None
    assert valid_date(None) is None


def test_normalize_tasks_cleans_owner_dates_and_duplicates():
    tasks = normalize_tasks([
        {"content": "修改 ERD", "owner": "未指定", "due_date": "2026-12-08"},
        {"content": "修改 ERD", "owner": "孟澤"},
        {"content": "写测试", "owner": "仕祁", "due_date": "下週"},
        "準備簡報",
        {"content": ""},
    ])
    assert tasks == [
        {"content": "修改 ERD", "owner": "", "due_date": "2026-12-08"},
        {"content": "寫測試", "owner": "仕祁", "due_date": None},
        {"content": "準備簡報", "owner": "", "due_date": None},
    ]


def test_str_list_strips_bullets():
    assert str_list(["- 重點一", "• 重點二", "重點一", ""]) == ["重點一", "重點二"]


def test_parse_corrections_only_keeps_text_that_exists():
    src = "我們在測Q問3.8 flash，nemo tron 不穩定"
    reply = '[{"from":"Q問3.8 flash","to":"Qwen3.8-Flash"},{"from":"不存在","to":"X"},{"from":"nemo tron","to":"nemo tron"}]'
    assert [c["to"] for c in parse_corrections(reply, src)] == ["Qwen3.8-Flash"]


def test_owner_placeholder_words_become_empty():
    assert normalize_tasks([{"content": "做事", "owner": "空字串"}, {"content": "做別的", "owner": '""'}]) == [
        {"content": "做事", "owner": "", "due_date": None}, {"content": "做別的", "owner": "", "due_date": None}]
