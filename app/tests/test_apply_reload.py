"""Neuladen nur für geänderte Dateien; geänderte Leitungs-Anmeldung braucht Neustart."""
from homepbx import apply as applymod

PJSIP = """[transport-udp]
type=transport
bind=0.0.0.0:5060

[trunk1-reg]
type=registration
server_uri=sip:{server}
line=yes

[100]
type=endpoint
callerid={cid}
"""


class FakeAMI:
    def __init__(self):
        self.cmds = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def command(self, cmd):
        self.cmds.append(cmd)


def _files(server="a.example", cid="Anna", dial="Dial(x)"):
    return {"pjsip.conf": PJSIP.format(server=server, cid=cid), "extensions.conf": dial}


def _apply(tmp_path, old, new):
    applymod.write_files(old, tmp_path / "conf", tmp_path / "bak")
    res = applymod.write_files(new, tmp_path / "conf", tmp_path / "bak")
    ami = FakeAMI()
    if res.changed:
        applymod.reload_asterisk(ami, res)
    return res, ami.cmds


def test_only_dialplan_changed_does_not_reload_pjsip(tmp_path):
    res, cmds = _apply(tmp_path, _files(), _files(dial="Dial(y)"))
    assert cmds == ["dialplan reload"]
    assert not res.restart_needed


def test_phone_change_reloads_pjsip(tmp_path):
    res, cmds = _apply(tmp_path, _files(), _files(cid="Max"))
    assert cmds == ["module reload res_pjsip.so"]
    assert not res.restart_needed and not res.lines_changed


def test_registration_change_needs_restart_and_skips_pjsip_reload(tmp_path):
    res, cmds = _apply(tmp_path, _files(), _files(server="b.example", dial="Dial(y)"))
    assert res.lines_changed and res.restart_needed
    assert "module reload res_pjsip.so" not in cmds
    assert "dialplan reload" in cmds
    assert any("Neustart" in m for m in res.messages)


def test_nothing_changed_sends_nothing(tmp_path):
    res, cmds = _apply(tmp_path, _files(), _files())
    assert cmds == [] and not res.changed


def test_unknown_file_reloads_everything():
    assert applymod.reload_commands(["neu.conf"]) == applymod.RELOAD_COMMANDS
