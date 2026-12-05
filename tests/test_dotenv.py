from pairwise.config import load_dotenv


def test_load_dotenv_parses_and_does_not_override(tmp_path, monkeypatch):
    monkeypatch.delenv("PW_A", raising=False)
    monkeypatch.delenv("PW_B", raising=False)
    monkeypatch.delenv("PW_C", raising=False)
    monkeypatch.setenv("PW_KEEP", "shell")
    f = tmp_path / ".env"
    f.write_text('﻿# comment\n\nPW_A=plain\nexport PW_B="quoted value"\nPW_C=\'x=y\'\nPW_KEEP=file\nnot a pair\n',
                 encoding="utf-8")
    import os
    assert sorted(load_dotenv(f)) == ["PW_A", "PW_B", "PW_C"]
    assert os.environ["PW_A"] == "plain"
    assert os.environ["PW_B"] == "quoted value"
    assert os.environ["PW_C"] == "x=y"
    assert os.environ["PW_KEEP"] == "shell"


def test_load_dotenv_missing_file(tmp_path):
    assert load_dotenv(tmp_path / ".env") == []
