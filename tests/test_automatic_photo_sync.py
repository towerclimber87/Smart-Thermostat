"""Exercise actual photo session HTTP handlers with three isolated stores.

Simulated private-network HTTP avoids opening ports or changing the host.
The real session key agreement, AES-GCM, manifest, image and deletion code run.
"""
import io
import json
from email.message import Message
from pathlib import Path
import tempfile
import time
import unittest
from urllib import error
from urllib.parse import urlparse
from unittest.mock import Mock, patch

import photo_frame
import photo_sync
import server
from test_photo_frame import jpeg


class Response(io.BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()


class AutomaticPhotoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stores = [photo_frame.PhotoStore(Path(tmp.name)/str(i)) for i in range(3)]
        for store in self.stores:
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS, enabled=True, syncEnabled=True))
        self.peers = [dict(name=f"Panel {i}", host=f"192.168.1.{110+i}", port=8080, id=f"{i+1:032x}") for i in range(3)]
        self.pins = ["0123"] * 3
        self.client = "192.168.1.110"
        self.clock_offset = 0
        self.requests = []
        photo_sync._SESSIONS.clear()
        photo_sync._ATTEMPTS.clear()
        self.addCleanup(photo_sync._SESSIONS.clear)
        self.addCleanup(photo_sync._ATTEMPTS.clear)
        # Each simulated server has independent RAM session state.
        self.sessions = [{} for _ in self.stores]
        self.attempts = [{} for _ in self.stores]
        ha = patch.object(server, "_ha_credentials_from_panel_config", side_effect=AssertionError("Photo sync accessed HA credentials"))
        ha.start()
        self.addCleanup(ha.stop)
        opener = patch.object(photo_sync.request, "build_opener", return_value=self)
        opener.start()
        self.addCleanup(opener.stop)

    def open(self, req, timeout):
        url = urlparse(req.full_url)
        remote = next(i for i, peer in enumerate(self.peers) if peer["host"] == url.hostname)
        headers = Message()
        for name, value in req.header_items():
            headers[name] = value
        headers["Content-Length"] = str(len(req.data))
        handler = Mock()
        handler.headers = headers
        handler.client_address = (self.client, 55123)
        handler.rfile = io.BytesIO(req.data)
        handler.wfile = io.BytesIO()
        self.requests.append((url.path, headers, req.data))
        remote_time = time.time()+self.clock_offset
        with patch.multiple(server, _PHOTO_STORE=self.stores[remote], _HOUSE_ID=self.peers[remote]["id"]), \
             patch.object(server, "_photo_pin", return_value=self.pins[remote]), \
             patch.multiple(photo_sync, _SESSIONS=self.sessions[remote], _ATTEMPTS=self.attempts[remote]), \
             patch.object(photo_sync.time, "time", return_value=remote_time):
            if url.path == photo_sync.SESSION_PATH:
                server._photo_sync_session_request(handler)
            elif url.path == "/api/photo-sync":
                server._photo_sync_request(handler)
            else:
                raise AssertionError(url.path)
        status = handler.send_response.call_args.args[0]
        if status != 200:
            raise error.HTTPError(req.full_url, status, "Denied", {}, None)
        return Response(handler.wfile.getvalue())

    def pull(self, local, remote, pin=None):
        self.client = self.peers[local]["host"]
        return photo_sync.sync_peer_automatic(self.stores[local], self.peers[remote], pin or self.pins[local])

    def test_source_upload_pushes_to_all_online_displays(self):
        source = self.stores[0]
        photo = source.add("new-family.jpg", jpeg(80,60))["photos"][0]
        art = source.artwork.add("new-wall-art.jpg", jpeg(80,60,"blue"))["photos"][0]
        # Only the source initiates the exchange: recipients do not poll.
        for i in (1,2):
            self.assertEqual(self.pull(0,i),"Synced")
            peer = self.stores[i]
            self.assertEqual(peer.snapshot()["photos"],[photo])
            self.assertEqual(peer.artwork.snapshot()["photos"],[art])
            self.assertEqual(peer.path_for(photo["id"]).read_bytes(),source.path_for(photo["id"]).read_bytes())
            self.assertEqual(peer.artwork.path_for(art["id"]).read_bytes(),source.artwork.path_for(art["id"]).read_bytes())
        # Idle passes never rewrite images or the receiver manifest.
        before = self.stores[1].manifest.stat().st_mtime_ns
        self.assertEqual(self.pull(0,1),"Synced")
        self.assertEqual(before,self.stores[1].manifest.stat().st_mtime_ns)
        # A receiver that was offline is picked up by the regular retry.
        new = source.add("after-offline.jpg",jpeg(80,60,"green"))["photos"][-1]
        self.assertEqual(self.pull(0,1),"Synced")
        self.assertNotIn(new,self.stores[2].snapshot()["photos"])
        self.assertEqual(self.pull(0,2),"Synced")
        self.assertIn(new,self.stores[2].snapshot()["photos"])
        self.stores[2].remove(new["id"])
        self.assertEqual(self.pull(0,2),"Synced")
        self.assertNotIn(new,self.stores[2].snapshot()["photos"])
        self.assertNotIn(new,source.snapshot()["photos"])

    def test_push_rejects_wrong_pin_and_disabled_receiver(self):
        self.stores[0].add("private.jpg",jpeg(80,60))
        with self.assertRaises(error.HTTPError) as denied:
            self.pull(0,1,"9999")
        self.assertEqual(denied.exception.code,403)
        self.assertFalse(self.stores[1].snapshot()["photos"])
        self.stores[1].save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=False))
        with self.assertRaises(error.HTTPError) as disabled:
            self.pull(0,1)
        self.assertEqual(disabled.exception.code,409)
        self.assertFalse(self.stores[1].snapshot()["photos"])

    def test_automatic_three_panel_merge_and_offline_deletions(self):
        self.stores[0].add("family.jpg", jpeg(80,60))
        self.assertEqual(self.pull(1,0), "Synced")
        self.assertEqual(self.pull(2,1), "Synced")
        photo_id = self.stores[0].snapshot()["photos"][0]["id"]
        for store in self.stores:
            self.assertEqual(store.snapshot()["photos"][0]["id"], photo_id)
        # No separate group key exists on any panel.
        self.assertTrue(all(store.sync_key() is None for store in self.stores))
        # A deletion copied through peers survives offline rejoin.
        self.stores[1].remove(photo_id)
        self.pull(0,1)
        self.pull(2,0)
        for store in self.stores:
            self.assertFalse(store.snapshot()["photos"])
            self.assertIn(photo_id, store.snapshot()["deleted"])
        for path, headers, raw in self.requests:
            if path == photo_sync.SESSION_PATH:
                self.assertEqual(set(json.loads(raw)), {"publicKey","houseId"})
            else:
                self.assertIsNotNone(headers.get("X-IHA-Photo-Session"))
                self.assertNotIn(b"family.jpg", raw)
                self.assertNotIn(b'"op"', raw)

    def test_artwork_and_photos_sync_independently(self):
        photos, art = self.stores[0], self.stores[0].artwork
        photo_id = photos.add("family.jpg",jpeg(40,30))["photos"][0]["id"]
        art_id = art.add("painting.jpg",jpeg(40,30,"blue"))["photos"][0]["id"]
        self.assertEqual(self.pull(1,0),"Synced")
        self.assertEqual(self.pull(2,1),"Synced")
        for store in self.stores:
            self.assertEqual([p["id"] for p in store.snapshot()["photos"]],[photo_id])
            self.assertEqual([p["id"] for p in store.artwork.snapshot()["photos"]],[art_id])
        self.stores[1].artwork.remove(art_id)
        self.pull(0,1)
        self.pull(2,0)
        for store in self.stores:
            self.assertFalse(store.artwork.snapshot()["photos"])
            self.assertIn(art_id,store.artwork.snapshot()["deleted"])
            self.assertEqual(len(store.snapshot()["photos"]),1)

    def test_automatic_session_handles_skew_without_changing_system_clock(self):
        self.stores[0].add("clock.jpg", jpeg(40,30))
        self.clock_offset = 7200
        self.assertEqual(self.pull(1,0), "Synced")
        self.assertEqual(len(self.stores[1].snapshot()["photos"]), 1)
        self.assertGreaterEqual(sum(path == "/api/photo-sync" for path,_,_ in self.requests),4)

    def test_wrong_pin_rejected_and_session_invalidated(self):
        self.stores[0].add("private.jpg", jpeg(40,30))
        with self.assertRaises(error.HTTPError) as denied:
            self.pull(1,0,"9999")
        self.assertEqual(denied.exception.code,403)
        self.assertFalse(self.sessions[0])
        self.assertFalse(self.stores[1].snapshot()["photos"])
        self.assertEqual(self.pull(1,0),"Synced")

    def test_disabled_and_unauthenticated_peers_denied(self):
        self.stores[0].save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=False))
        with self.assertRaises(error.HTTPError) as disabled:
            self.pull(1,0)
        self.assertEqual(disabled.exception.code,409)
        self.stores[0].save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=True))
        # Legacy, plaintext or pre-session requests get no photo data.
        with self.assertRaises(error.HTTPError) as denied:
            photo_sync.fetch(self.peers[0], b"x"*32, {"op":"manifest"})
        self.assertEqual(denied.exception.code,403)

    def test_existing_pin_only_and_session_revocation(self):
        with patch.object(server, "_photo_pin", return_value="0123"), \
             patch.object(server, "_PHOTO_STORE", Mock(sync_key=Mock(side_effect=AssertionError("old key consulted")))):
            self.assertEqual(server._photo_sync_pin(),"0123")
        self.client = self.peers[1]["host"]
        token, key = photo_sync.open_session(self.peers[0],"0123")
        self.pins[0] = "4567"
        with self.assertRaises(error.HTTPError) as denied:
            photo_sync.fetch(self.peers[0],key,{"op":"manifest"},session=token)
        self.assertEqual(denied.exception.code,403)
        self.assertFalse(self.sessions[0])

    def test_session_rate_limit_and_ip_binding(self):
        self.client = self.peers[1]["host"]
        token, key = photo_sync.open_session(self.peers[0],"0123")
        self.client = self.peers[2]["host"]
        with self.assertRaises(error.HTTPError) as denied:
            photo_sync.fetch(self.peers[0],key,{"op":"manifest"},session=token)
        self.assertEqual(denied.exception.code,403)
        self.client = self.peers[1]["host"]
        for _ in range(5):
            photo_sync.open_session(self.peers[0],"0123")
        with patch.object(photo_sync.time,"sleep"):
            with self.assertRaises(error.HTTPError) as busy:
                photo_sync.open_session(self.peers[0],"0123")
            self.assertEqual(busy.exception.code,429)
