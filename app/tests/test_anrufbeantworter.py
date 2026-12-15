"""Block „Anrufbeantworter“ auf der Telefon-Seite und Anzeige des Anrufwegs."""
from .test_web import client  # noqa: F401  (Fixture)
def test_phone_answering_machine_block(client):
    client.post("/telefone/neu", data={"internal_number": "200", "name": "Zoiper", "enabled": "on"})
    # "zur Mailbox" ohne Mailbox legt eine an (Nummer = interne Nummer)
    client.post("/telefone/1", data={"name": "Zoiper", "mailbox_id": "", "noanswer_mode": "mailbox",
                                     "noanswer": "hangup:", "enabled": "on"})
    e = client.app.state.conn.execute("SELECT * FROM extension WHERE id = 1").fetchone()
    box = client.app.state.conn.execute("SELECT * FROM mailbox").fetchone()
    assert box["number"] == "200" and e["mailbox_id"] == box["id"]
    assert (e["noanswer_type"], e["noanswer_id"]) == ("voicemail", box["id"])
    page = client.get("/telefone/1").text
    assert 'value="mailbox" checked' in page
    # Ablauf auf der Seite "Eingehende Anrufe"
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "T", "auth_password": "x",
                                        "numbers": "030 5550104"})
    client.post("/eingehend/1", data={"target": "extension:1"})
    assert "Ablauf: Telefon 200 Zoiper (30 s) → Mailbox: 200 Zoiper" in client.get("/eingehend").text
    # auflegen
    client.post("/telefone/1", data={"name": "Zoiper", "mailbox_id": str(box["id"]), "noanswer_mode": "hangup",
                                     "enabled": "on"})
    e = client.app.state.conn.execute("SELECT * FROM extension WHERE id = 1").fetchone()
    assert e["noanswer_type"] == "hangup" and e["mailbox_id"] == box["id"]

