# -*- coding: utf-8 -*-
"""Safety guards in tools.file_tool: no silent overwrites, and `delete`
refuses the user's main folders (and anything that contains them)."""

import tools.file_tool as file_tool


def _roots(monkeypatch, *roots):
    monkeypatch.setattr(file_tool, "_protected_roots", lambda: [r.resolve() for r in roots])


# ── delete ──────────────────────────────────────────────────────────────────

def test_delete_refuses_a_protected_root(tmp_path, monkeypatch):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    (desktop / "keep.txt").write_text("precious")
    _roots(monkeypatch, desktop)

    result = file_tool.delete_path(str(desktop))

    assert result.success is False
    assert (desktop / "keep.txt").exists()


def test_delete_refuses_a_folder_that_contains_a_protected_root(tmp_path, monkeypatch):
    users = tmp_path / "Users"
    home = users / "me"
    home.mkdir(parents=True)
    _roots(monkeypatch, home)

    result = file_tool.delete_path(str(users))

    assert result.success is False
    assert home.exists()


def test_delete_still_works_inside_a_protected_root(tmp_path, monkeypatch):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    junk = desktop / "old_folder"
    junk.mkdir()
    (junk / "a.txt").write_text("x")
    _roots(monkeypatch, desktop)

    result = file_tool.delete_path(str(junk))

    assert result.success is True
    assert not junk.exists()
    assert desktop.exists()


# ── create ──────────────────────────────────────────────────────────────────

def test_create_does_not_overwrite_existing_file(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_text("original")

    result = file_tool.create_file(str(target), "replacement")

    assert result.success is False
    assert target.read_text() == "original"


def test_create_makes_a_new_file(tmp_path):
    target = tmp_path / "sub" / "new.txt"

    result = file_tool.create_file(str(target), "hello")

    assert result.success is True
    assert target.read_text() == "hello"


# ── move / copy / rename ────────────────────────────────────────────────────

def test_move_refuses_to_overwrite_existing_file(tmp_path):
    src = tmp_path / "a.txt"
    dst = tmp_path / "b.txt"
    src.write_text("A")
    dst.write_text("B")

    result = file_tool.move_path(str(src), str(dst))

    assert result.success is False
    assert src.read_text() == "A" and dst.read_text() == "B"


def test_move_into_existing_folder_works(tmp_path):
    src = tmp_path / "a.txt"
    folder = tmp_path / "dest"
    src.write_text("A")
    folder.mkdir()

    result = file_tool.move_path(str(src), str(folder))

    assert result.success is True
    assert (folder / "a.txt").read_text() == "A"
    assert not src.exists()


def test_move_into_folder_refuses_when_same_name_already_there(tmp_path):
    src = tmp_path / "a.txt"
    folder = tmp_path / "dest"
    src.write_text("NEW")
    folder.mkdir()
    (folder / "a.txt").write_text("OLD")

    result = file_tool.move_path(str(src), str(folder))

    assert result.success is False
    assert (folder / "a.txt").read_text() == "OLD"
    assert src.exists()


def test_copy_refuses_to_overwrite_existing_file(tmp_path):
    src = tmp_path / "a.txt"
    dst = tmp_path / "b.txt"
    src.write_text("A")
    dst.write_text("B")

    result = file_tool.copy_path(str(src), str(dst))

    assert result.success is False
    assert dst.read_text() == "B"


def test_copy_refuses_to_merge_into_existing_folder(tmp_path):
    src = tmp_path / "proj"
    dst = tmp_path / "backup"
    src.mkdir()
    (src / "f.txt").write_text("NEW")
    dst.mkdir()
    (dst / "f.txt").write_text("OLD")

    result = file_tool.copy_path(str(src), str(dst))

    assert result.success is False
    assert (dst / "f.txt").read_text() == "OLD"


def test_copy_folder_to_new_location_works(tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    (src / "f.txt").write_text("data")
    dst = tmp_path / "copy_of_proj"

    result = file_tool.copy_path(str(src), str(dst))

    assert result.success is True
    assert (dst / "f.txt").read_text() == "data"


def test_rename_rejects_a_path_as_the_new_name(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("A")

    for bad in ["..\\evil.txt", "../evil.txt", "sub/evil.txt", "..", ""]:
        result = file_tool.rename_path(str(src), bad)
        assert result.success is False
    assert src.exists()


def test_rename_refuses_existing_name_and_allows_free_name(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("A")
    b.write_text("B")

    assert file_tool.rename_path(str(a), "b.txt").success is False
    assert b.read_text() == "B"

    assert file_tool.rename_path(str(a), "c.txt").success is True
    assert (tmp_path / "c.txt").read_text() == "A"
