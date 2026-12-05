import pytest

from pairwise.tasks import Task, TaskError, load_tasks


def write(tmp_path, name, text):
    d = tmp_path / "tasks"
    d.mkdir(exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")
    return d


def test_single_task(tmp_path):
    d = write(tmp_path, "a.yaml", """
- id: ruq-pain-1679
  patient_id: 1679
  prompt: "  What matters for the RUQ workup?  "
""")
    assert load_tasks(d) == [Task(id="ruq-pain-1679", patient_id=1679, prompt="What matters for the RUQ workup?")]


def test_template_expands_per_patient(tmp_path):
    d = write(tmp_path, "a.yaml", """
- id: previsit
  patient_ids: [1679, 1680]
  prompt: "Summarise patient {patient_id}."
  effort: medium
  mask: false
""")
    tasks = load_tasks(d)
    assert [t.id for t in tasks] == ["previsit-1679", "previsit-1680"]
    assert tasks[1].prompt == "Summarise patient 1680."
    assert tasks[0].effort == "medium" and tasks[0].mask is False


def test_files_load_in_name_order(tmp_path):
    write(tmp_path, "b.yaml", "- {id: b-1, patient_id: 2, prompt: x}\n")
    d = write(tmp_path, "a.yml", "- {id: a-1, patient_id: 1, prompt: x}\n")
    assert [t.id for t in load_tasks(d)] == ["a-1", "b-1"]


def test_missing_dir_gives_no_tasks(tmp_path):
    assert load_tasks(tmp_path / "nope") == []


@pytest.mark.parametrize("text, message", [
    ("- {id: Bad_ID, patient_id: 1, prompt: x}\n", "must match"),
    ("- {id: a, prompt: x}\n", "exactly one of patient_id or patient_ids"),
    ("- {id: a, patient_id: 1, patient_ids: [2], prompt: x}\n", "exactly one of patient_id or patient_ids"),
    ("- {id: a, patient_id: '1', prompt: x}\n", "positive integer"),
    ("- {id: a, patient_id: 1, prompt: ''}\n", "non-empty string"),
    ("- {id: a, patient_id: 1, prompt: x, effort: extreme}\n", "effort must be one of"),
    ("- {id: a, patient_id: 1, prompt: x, colour: red}\n", "unknown field(s): colour"),
    ("{id: a}\n", "top level must be a list"),
])
def test_invalid_entries_name_file_and_entry(tmp_path, text, message):
    d = write(tmp_path, "bad.yaml", text)
    with pytest.raises(TaskError) as e:
        load_tasks(d)
    assert "bad.yaml" in str(e.value)
    assert message in str(e.value)


def test_duplicate_ids_across_files(tmp_path):
    write(tmp_path, "a.yaml", "- {id: dup-1, patient_id: 1, prompt: x}\n")
    d = write(tmp_path, "b.yaml", "- {id: dup, patient_ids: [1], prompt: x}\n")
    with pytest.raises(TaskError, match="duplicate task id 'dup-1'"):
        load_tasks(d)


def test_yaml_syntax_error_names_file(tmp_path):
    d = write(tmp_path, "bad.yaml", "- {id: a, patient_id: 1, prompt: [unclosed\n")
    with pytest.raises(TaskError) as e:
        load_tasks(d)
    assert str(e.value).startswith("bad.yaml: invalid YAML:")


@pytest.mark.parametrize("tid", ["con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9"])
def test_windows_reserved_ids_are_rejected(tmp_path, tid):
    d = write(tmp_path, "bad.yaml", f"- {{id: {tid}, patient_id: 1, prompt: x}}\n")
    with pytest.raises(TaskError, match="reserved"):
        load_tasks(d)


def test_reserved_check_is_case_insensitive():
    from pairwise.tasks import is_reserved_id

    assert is_reserved_id("CON") and is_reserved_id("Lpt3") and is_reserved_id("nul")
    assert not is_reserved_id("com10") and not is_reserved_id("console") and not is_reserved_id("con-1")


@pytest.mark.parametrize("tid", ["com10", "console", "con-1", "lpt0", "com"])
def test_near_reserved_ids_are_allowed(tmp_path, tid):
    d = write(tmp_path, "ok.yaml", f"- {{id: {tid}, patient_id: 1, prompt: x}}\n")
    assert [t.id for t in load_tasks(d)] == [tid]


def test_template_base_id_that_is_reserved_is_rejected(tmp_path):
    d = write(tmp_path, "bad.yaml", "- {id: aux, patient_ids: [1, 2], prompt: x}\n")
    with pytest.raises(TaskError, match="reserved"):
        load_tasks(d)
