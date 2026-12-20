"""Config file parsing."""

from pathlib import Path

import pytest

from findpane.config import ConfigError, load


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p


def test_defaults_without_a_file(tmp_path: Path) -> None:
    cfg = load(tmp_path / "missing.toml")
    assert [h.name for h in cfg.hosts] == ["local"]
    assert cfg.hosts[0].ssh is None
    assert cfg.ranker.kind == "words"
    assert cfg.summarizer is None
    assert cfg.apps == ["claude-code", "codex", "pi"]
    assert cfg.top == 3


def test_full_file(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, """
apps = ["claude-code"]
tail_lines = 40
top = 5
summarizer = "local"
state_dir = "~/fp-state"

[ranker]
kind = "llm"
model = "cloud"

[models.local]
base_url = "http://fractal:8080/v1"

[models.cloud]
base_url = "https://example.test/v1"
model = "fast-1"
api_key_env = "EXAMPLE_KEY"

[[hosts]]
name = "macbook"
rex = "/Applications/Rex.app/rex"

[[hosts]]
name = "mini"
ssh = "mini"
summarizer = "local"
"""))
    assert cfg.apps == ["claude-code"]
    assert cfg.tail_lines == 40 and cfg.top == 5
    assert cfg.state_dir == Path("~/fp-state").expanduser()
    assert cfg.summarizer == "local"
    assert cfg.ranker.kind == "llm" and cfg.ranker.model == "cloud"
    assert cfg.models["local"].model == ""
    assert cfg.models["cloud"].api_key_env == "EXAMPLE_KEY"
    mac, mini = cfg.hosts
    assert mac.rex == "/Applications/Rex.app/rex" and mac.ssh is None
    assert mini.ssh == "mini" and mini.summarizer == "local"
    assert mac.summarizer == "local"  # the global default


def test_a_host_can_opt_out_of_summaries(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, """
summarizer = "local"
[models.local]
base_url = "http://x/v1"
[[hosts]]
name = "work"
summarizer = false
"""))
    assert cfg.hosts[0].summarizer is None


def test_a_private_host_gets_no_summarizer(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, """
summarizer = "local"
[models.local]
base_url = "http://x/v1"
[[hosts]]
name = "work"
private = true
"""))
    assert cfg.hosts[0].private and cfg.hosts[0].summarizer is None


def test_unknown_model_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nope"):
        load(write(tmp_path, 'summarizer = "nope"\n'))


def test_llm_ranker_needs_a_model(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="ranker"):
        load(write(tmp_path, '[ranker]\nkind = "llm"\n'))


def test_duplicate_host_names_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="twice"):
        load(write(tmp_path, '[[hosts]]\nname = "a"\n[[hosts]]\nname = "a"\n'))


def test_unknown_keys_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="tail_line"):
        load(write(tmp_path, "tail_line = 3\n"))


def test_bad_toml_names_the_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="config.toml"):
        load(write(tmp_path, "apps = [\n"))


def test_model_extra_body(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, """
[models.m]
base_url = "http://x/v1/"
extra_body = { reasoning_effort = "low" }
"""))
    assert cfg.models["m"].extra_body == {"reasoning_effort": "low"}
    assert cfg.models["m"].base_url == "http://x/v1"


def test_apps_must_be_a_list_of_names(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="apps"):
        load(write(tmp_path, 'apps = "codex"\n'))


def test_summarizer_false_at_the_top(tmp_path: Path) -> None:
    assert load(write(tmp_path, "summarizer = false\n")).summarizer is None


@pytest.mark.parametrize("line", ['top = "three"', "top = 0", "tail_lines = 2.5",
                                  "min_score = true", "top = -1", "top = nan",
                                  "tail_lines = inf", "min_score = nan",
                                  "min_score = " + "9" * 400, "top = 0x" + "f" * 999,
                                  "min_score = " + "9" * 5000, "min_score = 1.5",
                                  '[models.m]\nbase_url = "x"\ntimeout = inf'])
def test_bad_numbers_are_config_errors(tmp_path: Path, line: str) -> None:
    with pytest.raises(ConfigError):
        load(write(tmp_path, line + "\n"))


def test_an_unreadable_config_path_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "findpane").write_text("")
    with pytest.raises(ConfigError):
        load(tmp_path / "findpane" / "config.toml")
    with pytest.raises(ConfigError):
        load(tmp_path)  # a folder, not a file
