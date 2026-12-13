# -*- coding: utf-8 -*-
"""memory.json is gitignored (personal data), so a fresh checkout doesn't have
one. load_memory() used to raise FileNotFoundError, failing context loading on
EVERY chat request. It must start empty instead, and never crash on a corrupt
file either."""

import json

import memory.memory_manager as mm


def _point_at(monkeypatch, tmp_path):
    monkeypatch.setattr(mm, "MEMORY_FILE", tmp_path / "memory.json")
    mm._invalidate_cache()


def test_missing_file_gives_empty_memory_instead_of_raising(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)

    memory = mm.load_memory()

    assert memory["contacts"] == {}
    assert memory["profile"] == {}
    assert memory["habits"] == []
    assert memory["preferences"] == {}
    assert not (tmp_path / "memory.json").exists()  # loading must not create it
    mm._invalidate_cache()


def test_helpers_work_on_empty_memory(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)

    assert mm.get_contact("Papa") == "Papa"  # unknown contact -> name unchanged
    assert mm.get_profile() == {}
    assert mm.get_habits() == []
    mm._invalidate_cache()


def test_defaults_are_not_shared_between_loads(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)
    first = mm.load_memory()
    first["contacts"]["x"] = "y"
    mm._invalidate_cache()

    assert mm.load_memory()["contacts"] == {}
    mm._invalidate_cache()


def test_save_then_load_round_trips(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)

    mm.add_contact("papa", "Rajesh Kumar")
    mm._invalidate_cache()

    assert mm.get_contact("Papa") == "Rajesh Kumar"
    assert json.loads((tmp_path / "memory.json").read_text(encoding="utf-8"))["contacts"]["papa"] == "Rajesh Kumar"
    mm._invalidate_cache()


def test_corrupt_file_is_moved_aside_not_overwritten_or_fatal(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)
    (tmp_path / "memory.json").write_text("{ this is not json", encoding="utf-8")

    memory = mm.load_memory()

    assert memory["contacts"] == {}
    backups = list(tmp_path.glob("memory.corrupt-*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{ this is not json"
    mm._invalidate_cache()


def test_non_object_json_is_treated_as_corrupt(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)
    (tmp_path / "memory.json").write_text("[1, 2, 3]", encoding="utf-8")

    assert mm.load_memory()["contacts"] == {}
    assert len(list(tmp_path.glob("memory.corrupt-*.json"))) == 1
    mm._invalidate_cache()


def test_existing_valid_file_is_loaded_unchanged(tmp_path, monkeypatch):
    _point_at(monkeypatch, tmp_path)
    (tmp_path / "memory.json").write_text(
        json.dumps({"profile": {"name": "Saurav"}, "contacts": {}, "habits": [], "preferences": {}}),
        encoding="utf-8",
    )

    assert mm.get_profile() == {"name": "Saurav"}
    assert list(tmp_path.glob("memory.corrupt-*.json")) == []
    mm._invalidate_cache()
