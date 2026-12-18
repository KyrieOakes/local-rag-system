"""双击入口的故障边界。测试不启停用户服务，不向云端发送请求。"""

import os
from pathlib import Path

import pytest

from scripts import launch_local as app


def test_command_uses_this_project_and_fixed_python():
    entry = app.ROOT / "启动myRAG.command"
    assert os.access(entry, os.X_OK)
    assert "localrag" in entry.read_text()
    assert app.version().count(".") == 2


@pytest.mark.parametrize(
    "title,number",
    [("其他应用", "0.6.1"), ("myRAG · 本地资料库", None), (None, None)],
)
def test_never_reuse_an_unrelated_listener(monkeypatch, title, number):
    monkeypatch.setattr(app, "listening", lambda port: True)
    monkeypatch.setattr(app, "get_json", lambda *_: {"info": {"title": title, "version": number}})
    with pytest.raises(app.StartupError, match="15174"):
        app.running_version()


@pytest.mark.parametrize("fault", ["worker", "storage", "database", "web", "version", "none"])
def test_ready_includes_worker_and_frontend(monkeypatch, fault):
    def reply(port, path):
        return {
            "status": "ok",
            "database": fault != "database",
            "storage": fault != "storage",
            "worker": {"online": fault != "worker"},
        }

    monkeypatch.setattr(app, "get_json", reply)
    monkeypatch.setattr(app, "running_version", lambda: "0.5.6" if fault == "version" else "0.6.1")
    monkeypatch.setattr(
        app, "get", lambda *_: b"wrong" if fault == "web" else b'<div id="root"></div>'
    )
    assert app.ready("0.6.1") is (fault == "none")


@pytest.mark.parametrize("other", ["uid", "cmd", "cwd", "multiple", "ok"])
def test_stop_needs_same_project_and_interpreter(monkeypatch, other):
    command = str(Path(app.sys.executable).resolve()) + " -m backend.manage serve"
    values = iter(
        [
            "144\n145" if other == "multiple" else "144",
            str(os.getuid() + int(other == "uid")),
            command if other != "cmd" else command + " --other",
            "p144\nfcwd\nn" + str(app.ROOT if other != "cwd" else app.ROOT.parent),
        ]
    )
    monkeypatch.setattr(app, "capture", lambda *args, **kwargs: next(values))
    if other == "ok":
        assert app.owner_pid() == 144
    else:
        with pytest.raises(app.StartupError):
            app.owner_pid()


def test_readonly_model_probe_does_not_call_lms(monkeypatch):
    monkeypatch.setattr(app, "get_json", lambda *_: {})
    monkeypatch.setattr(app, "capture", lambda *a, **kw: pytest.fail("只读检查不启服务"))
    assert not app.ensure_embedding("test-embed", check=True)


def test_no_generation_or_download_when_embedding_missing(monkeypatch):
    monkeypatch.setattr(app, "get_json", lambda *_: {"data": [{"id": "other", "type": "llm"}]})
    monkeypatch.setattr(app, "listening", lambda _: True)
    monkeypatch.setattr(app.shutil, "which", lambda _: "/usr/bin/lms")
    monkeypatch.setattr(app, "capture", lambda *a, **kw: pytest.fail("不加载非向量模型"))
    assert not app.ensure_embedding("test-embed", check=False)


def test_only_load_the_matching_installed_embedding(monkeypatch):
    calls = []
    monkeypatch.setattr(app, "listening", lambda _: True)
    monkeypatch.setattr(app.shutil, "which", lambda _: "/usr/bin/lms")
    monkeypatch.setattr(
        app,
        "get_json",
        lambda *_: {
            "data": [
                {
                    "id": "test-embed",
                    "type": "embeddings",
                    "state": "loaded" if calls else "not-loaded",
                }
            ]
        },
    )
    monkeypatch.setattr(app, "capture", lambda *a, **kw: calls.append(a) or "")
    assert app.ensure_embedding("test-embed", check=False)
    assert len(calls) == 1 and calls[0][:3] == ("lms", "load", "test-embed")


def test_plain_output_has_no_ansi(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    app.show("ok", "已就绪")
    line = capsys.readouterr().out
    assert "已就绪" in line and "\033" not in line


@pytest.fixture
def simulated_launcher(monkeypatch, tmp_path):
    """命令、HTTP 和进程均为模拟，只使用临时锁目录。"""
    calls = []
    monkeypatch.setattr(app, "RUNTIME", tmp_path / "launcher")
    old = tmp_path / "dist"
    old.mkdir()
    (old / "index.html").write_text("old")
    monkeypatch.setattr(app, "WEB", old, raising=False)
    monkeypatch.setattr(app, "listening", lambda port: True)
    monkeypatch.setattr(app, "worker_alive", lambda pid: True, raising=False)
    monkeypatch.setattr(app, "capture", lambda *args, **kw: calls.append(args) or "")
    monkeypatch.setattr(app, "running_version", lambda: app.version())
    monkeypatch.setattr(app, "ready", lambda ver: True)
    monkeypatch.setattr(app, "owner_pid", lambda: 721)
    monkeypatch.setattr(app, "stop", lambda pid: calls.append(("stop", pid)))

    def prepare(new):
        calls.append("prepare")
        new.mkdir()
        (new / "index.html").write_text("new")
        assert (old / "index.html").read_text() == "old"

    monkeypatch.setattr(app, "prepare", prepare)
    monkeypatch.setattr(app, "environment", lambda check: calls.append(("check", check)))
    monkeypatch.setattr(
        app, "start_service", lambda version: calls.append(("start", version)) or object()
    )
    return calls


def test_double_click_reuses_without_migration_or_launch(simulated_launcher):
    assert app.main([]) == 0
    assert simulated_launcher == [("/usr/bin/open", app.ADDRESS)]


def test_read_only_check_does_not_create_logs(simulated_launcher):
    assert app.main(["--check"]) == 0
    assert simulated_launcher == [("check", True)]
    assert not app.RUNTIME.exists()


def test_restart_only_after_prepare_and_preserve_database(simulated_launcher):
    assert app.main(["--detach", "--restart", "--no-open"]) == 0
    assert (app.WEB / "index.html").read_text() == "new"
    assert simulated_launcher == [
        ("check", False),
        "prepare",
        ("stop", 721),
        ("start", app.version()),
    ]


def test_prepare_failure_leaves_current_process_untouched(monkeypatch, simulated_launcher):
    def fail(*_):
        raise app.StartupError("构建失败")

    monkeypatch.setattr(app, "prepare", fail)
    with pytest.raises(app.StartupError, match="构建失败"):
        app.main(["--restart"])
    assert simulated_launcher == [("check", False)]


def test_failed_start_restores_previous_page(monkeypatch, simulated_launcher):
    def fail(_):
        assert (app.WEB / "index.html").read_text() == "new"
        raise app.StartupError("无法上线")

    monkeypatch.setattr(app, "start_service", fail)
    with pytest.raises(app.StartupError, match="无法上线"):
        app.main(["--restart"])
    assert (app.WEB / "index.html").read_text() == "old"


def test_stop_can_recover_unresponsive_owned_server(monkeypatch, simulated_launcher):
    monkeypatch.setattr(app, "running_version", lambda: pytest.fail("停止只需核对进程身份"))
    assert app.main(["--stop"]) == 0
    assert simulated_launcher == [("stop", 721)]


def test_check_rejects_old_heartbeat_without_a_worker(monkeypatch, simulated_launcher):
    monkeypatch.setattr(app, "worker_alive", lambda _: False)
    with pytest.raises(app.StartupError, match="Worker"):
        app.main(["--check"])


def test_stop_leaves_model_and_database_services_alone(simulated_launcher):
    assert app.main(["--stop"]) == 0
    assert simulated_launcher == [("stop", 721)]


def test_second_launch_cannot_race_the_first(simulated_launcher):
    with app.exclusive(), pytest.raises(app.StartupError, match="另一个窗口"):
        app.main([])
    assert not simulated_launcher


def test_detach_does_not_automatically_take_over_old_service(monkeypatch, simulated_launcher):
    monkeypatch.setattr(app, "running_version", lambda: "0.0.1")
    monkeypatch.setattr(app.sys.stdin, "isatty", lambda: False)
    with pytest.raises(app.StartupError, match="restart"):
        app.main(["--detach"])
    assert not simulated_launcher


def test_process_identity_rechecked_before_sending_signal(monkeypatch):
    monkeypatch.setattr(app, "owner_pid", lambda: 372)
    monkeypatch.setattr(app.os, "kill", lambda *_: pytest.fail("不能停止另一进程"))
    with pytest.raises(app.StartupError, match="进程已更换"):
        app.stop(123)


def test_terminal_color_respects_interactive_output(monkeypatch):
    monkeypatch.setattr(app.sys.stdout, "isatty", lambda: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert app.color("✓", "1;32") == "\033[1;32m✓\033[0m"
    monkeypatch.setenv("TERM", "dumb")
    assert app.color("✓", "1;32") == "✓"


def test_stop_of_parent_keeps_preexisting_application(monkeypatch, simulated_launcher):
    monkeypatch.setattr(app, "capture", lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(
        app, "close_child", lambda *_: pytest.fail("复用其他窗口的服务时不应停止它")
    )
    assert app.main([]) == 0
    assert simulated_launcher == []


def test_interrupted_foreground_closes_only_own_child(monkeypatch, simulated_launcher):
    class Child:
        def wait(self):
            raise KeyboardInterrupt

    child = Child()
    monkeypatch.setattr(app, "running_version", lambda: None)
    monkeypatch.setattr(app, "start_service", lambda _: child)
    monkeypatch.setattr(app, "close_child", lambda proc: simulated_launcher.append(proc))
    assert app.main(["--no-open"]) == 0
    assert simulated_launcher == [("check", False), "prepare", child]
