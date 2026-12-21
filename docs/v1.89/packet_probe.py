"""Copy to dev/tests/test_packet_probe.py in a clean archive and run with pytest -s."""
import json

from anvil.services import context_packet
from tests.test_v18x_context_packet import _loop, _run, conn


def test_loop_packet_reads(conn):
    wid, slices, _ = _loop(conn)
    _run(conn, wid, slices["impl"], run_id="producer", status="completed",
         working_set_hash="ws-v1")
    rid = _run(conn, wid, slices["build"])
    for warm in (False, True):
        counts = []
        for _ in range(5):
            queries = []
            conn.set_trace_callback(queries.append)
            try:
                packet = context_packet.build_context_packet(conn, run_id=rid, warm=warm)
            finally:
                conn.set_trace_callback(None)
            assert packet.warm is warm and not packet.blocked
            counts.append(len(queries))
        print(json.dumps({"warm": warm, "statements": counts,
                          "blocks": [b["name"] for b in packet.blocks]}))
