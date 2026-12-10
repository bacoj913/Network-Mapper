import json
import unittest

from dante_mapper import directout, topology


def state(model="PRODIGY.MP"):
    """A made-up device state, in the shape the device sends it."""
    return {
        "device_info": {"model": model, "name": "PRODIGY-TEST", "serial_number": "TEST-0001",
                        "image_build": [2, 4], "cored_tag": "x"},
        "settings": {
            "input_labels": ["MADI 1", "MADI 2"], "input_mute": [0, 1],
            "input_polarity": [0, 1], "input_trim": [0.0, -3.5],
            "output_labels": ["Dante 1", "Dante 2", "Dante 3"], "mute": [0, 0, 1],
            "output_polarity": [0, 0, 0], "output_trim": [0.0, 0.0, 0.0],
            "output_gain": [0.0, -6.0, -144.0],
            "easy_routing": ["madi_1", "madi_2", None],
        },
        "status": {"ref_frequency": 48000, "warnings": {"active": False, "message": ""},
                   "ears_status": [{"active": 0}, {"active": 1}], "gpi": [False, True]},
        "snapshots": [{"name": "Show", "valid": True, "position": 0},
                      {"name": "", "valid": False}, {"name": "Rehearsal", "valid": True,
                                                     "position": 1}],
        "last_snapshot_recalled_name": "Show",
    }


class FakeDevice:
    """A DirectOut device on TCP 5003: answers get, set, cmd; sends updates."""

    def __init__(self, model="PRODIGY.MP", answer=True, refuse=False):
        self.state = state(model)
        self.answer, self.refuse = answer, refuse
        self.got = []
        self.out = b""

    def __call__(self, address, timeout):  # (as socket.create_connection)
        return self

    def settimeout(self, _):
        pass

    def sendall(self, data):
        for line in data.decode().splitlines():
            m = json.loads(line)
            self.got.append(m)
            if not self.answer:
                continue
            if m["type"] == "get":
                reply = {"type": "get_resp", "payload": self.state, "seq": m["seq"]}
            elif self.refuse:
                reply = {"type": "error", "payload": "not allowed", "seq": m["seq"]}
            else:
                reply = {"type": "ack", "seq": m["seq"]}
            self.out += (json.dumps(reply) + "\n").encode()

    def recv(self, _n):
        if not self.out:
            import socket
            raise socket.timeout()
        data, self.out = self.out, b""
        return data

    def close(self):
        pass


class Protocol(unittest.TestCase):

    def test_paths_and_merge(self):
        self.assertEqual(directout.path_parts("/settings/output_gain/3"),
                         ["settings", "output_gain", 3])
        s = state()
        self.assertEqual(directout.get(s, "/settings/output_gain/1"), -6.0)
        self.assertIsNone(directout.get(s, "/settings/output_gain/9"))
        # An update: objects merged, a list as [index, value] pairs.
        directout.merge(s, {"settings": {"output_gain": [[2, -10.0]],
                                         "output_labels": [[0, "PA L"]]},
                            "status": {"ref_frequency": 96000}})
        self.assertEqual(s["settings"]["output_gain"], [0.0, -6.0, -10.0])
        self.assertEqual(s["settings"]["output_labels"][0], "PA L")
        self.assertEqual(s["status"]["ref_frequency"], 96000)
        self.assertEqual(s["status"]["gpi"], [False, True])  # (kept)

    def test_reading(self):
        r = directout.reading_from("192.0.2.30", state())
        self.assertEqual((r["model"], r["name"], r["serial"], r["firmware"]),
                         ("PRODIGY.MP", "PRODIGY-TEST", "TEST-0001", "2.4"))
        outs = directout.channels(r, "output")
        self.assertEqual([(o["label"], o["mute"], o["gain"]) for o in outs],
                         [("Dante 1", 0, 0.0), ("Dante 2", 0, -6.0), ("Dante 3", 1, -144.0)])
        self.assertEqual(outs[1]["paths"]["gain"], "/settings/output_gain/1")
        self.assertEqual(outs[2]["paths"]["mute"], "/settings/mute/2")
        ins = directout.channels(r, "input")
        self.assertEqual(ins[1]["paths"]["mute"], "/settings/input_mute/1")
        # MAVEN.A: outputs muted at output_mute, routed at routing.
        maven = directout.reading_from("192.0.2.31", dict(state("MAVEN.A")))
        self.assertEqual(directout.channels(maven, "output")[0]["paths"]["mute"],
                         "/settings/output_mute/0")
        self.assertEqual(directout.routing(r)[0], {"index": 1, "label": "Dante 1",
                                                   "source": "madi_1",
                                                   "path": "/settings/easy_routing/0"})
        self.assertEqual([s["name"] for s in directout.snapshots(r)], ["Show", "Rehearsal"])
        rows = dict((n, (t, m)) for n, t, m in directout.status(r))
        self.assertEqual(rows["Sample Rate"], ("48 kHz", None))
        self.assertEqual(rows["EARS 2"], ("Backup", "warn"))
        self.assertEqual(directout.problems("PRODIGY-TEST", r),
                         [("warning", "PRODIGY-TEST: EARS 2 on its backup input")])

    def test_read_send_command(self):
        fake = FakeDevice()
        r = directout.read("192.0.2.30", connect=fake, timeout=0.5)
        self.assertEqual(r["model"], "PRODIGY.MP")
        directout.send("192.0.2.30", "/settings/output_gain/1", -3.0, connect=fake,
                       timeout=0.5)
        self.assertEqual(fake.got[-1]["obj"], ["settings", "output_gain", 1])
        self.assertEqual(fake.got[-1]["payload"], -3.0)
        directout.command("192.0.2.30", "recall_snapshot_2", connect=fake, timeout=0.5)
        self.assertEqual(fake.got[-1], {"type": "cmd", "payload": "recall_snapshot_2",
                                        "seq": 1})
        with self.assertRaises(directout.DirectOutError):
            directout.send("192.0.2.30", "/settings/mute/0", 1,
                           connect=FakeDevice(refuse=True), timeout=0.5)
        with self.assertRaises(directout.DirectOutError):
            directout.read("192.0.2.30", connect=FakeDevice(answer=False), timeout=0.3)


class Scan(unittest.TestCase):

    def test_found_by_name_and_typed(self):
        raw = {"devices": {
            "p": {"name": "PRODIGY-MP-1", "ips": ["192.0.2.30"], "services": {}},
            "c": {"name": "FOH", "ips": ["192.0.2.10"],
                  "services": {"cmc": {"txt": {"model": "CL5"}}}}}}
        asked, logged = [], []

        def read(ip):
            asked.append(ip)
            if ip == "192.0.2.40":
                raise directout.DirectOutError("no answer on port 5003")
            return directout.reading_from(ip, state())
        topology._read_directout(raw, logged.append, "192.0.2.40, not-an-address", read)
        self.assertEqual(sorted(asked), ["192.0.2.30", "192.0.2.40"])
        self.assertIn("192.0.2.30", raw["directout"])
        # The typed address that did not answer is reported; one found by name is not.
        self.assertEqual(list(raw["directout_errors"]), ["192.0.2.40"])


if __name__ == "__main__":
    unittest.main()
