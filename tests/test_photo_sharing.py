"""Network share coordination, importer and authenticated multi-panel synchronization."""
import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest

import photo_frame
import photo_share
import photo_sync
from test_photo_frame import jpeg

def load_script(name):
    path=Path(__file__).resolve().parents[1]/"scripts"/(name+".py")
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class SharingTests(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.a,self.b,self.c=(photo_frame.PhotoStore(self.root/n) for n in ("a","b","c"))
        self.key=photo_sync.key_from_token("a"*100)
        for store in (self.a,self.b,self.c):
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=True))

    def transfer(self,peer,key,payload):
        raw=photo_sync.seal(key,dict(payload,time=time.time()),b":request")
        response=photo_sync.handle_request(peer,self.key,raw)
        return photo_sync.unseal(key,response,b":response:"+hashlib.sha256(raw).digest())

    def sync(self,local,remote):
        return photo_sync.sync_peer(local,remote,self.key,transfer=self.transfer)

    def test_three_panels_offline_delete_and_rejoin(self):
        self.a.add("holiday.jpg",jpeg(100,64))
        self.assertEqual(self.sync(self.b,self.a),"Synced")
        self.sync(self.c,self.b)
        photo_id=self.a.snapshot()["photos"][0]["id"]
        for store in (self.a,self.b,self.c):
            self.assertEqual(store.snapshot()["photos"][0]["id"],photo_id)
            self.assertTrue(store.path_for(photo_id).exists())
        # C remains offline while A and B exchange deletion.
        self.b.remove(photo_id)
        self.sync(self.a,self.b)
        self.sync(self.a,self.c)
        self.assertFalse(self.a.snapshot()["photos"])
        self.sync(self.c,self.a)
        self.assertFalse(self.c.snapshot()["photos"])
        self.assertFalse(self.c.path_for(photo_id).exists())
        self.assertIn(photo_id,self.c.snapshot()["deleted"])
        # A fresh upload of the same file has a new identity.
        self.c.add("holiday.jpg",jpeg(100,64))
        self.sync(self.a,self.c)
        self.assertNotEqual(self.a.snapshot()["photos"][0]["id"],photo_id)

    def test_wrong_key_disabled_and_integrity(self):
        with self.assertRaises(Exception):
            self.transfer(self.a,b"x"*32,{"op":"manifest"})
        self.a.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=False))
        with self.assertRaisesRegex(ValueError,"disabled"):
            self.transfer(self.a,self.key,{"op":"manifest"})
        with self.assertRaisesRegex(ValueError,"integrity"):
            self.b.add_synced("f"*32,"bad.jpg",jpeg(20,20),"a"*64)
        raw=photo_sync.seal(self.key,{"op":"manifest","time":time.time()-500},b":request")
        with self.assertRaisesRegex(ValueError,"clock"):
            photo_sync.handle_request(self.b,self.key,raw)

    def test_capacity_preserves_both_libraries(self):
        data=jpeg(20,20)
        for i in range(60):
            self.a.add(f"{i}.jpg",data)
        self.b.add("extra.jpg",data)
        self.assertIn("limit",self.sync(self.a,self.b))
        self.assertEqual(len(self.a.snapshot()["photos"]),60)
        self.assertEqual(len(self.b.snapshot()["photos"]),1)

    def test_custom_key_can_match_across_units(self):
        self.a.save_sync_key("long-test-key-shared-by-house")
        self.b.save_sync_key("long-test-key-shared-by-house")
        self.assertEqual(self.a.sync_key(),self.b.sync_key())
        self.assertEqual((self.a.directory/".sync-key").stat().st_mode&0o777,0o600)
        self.a.save_sync_key("")
        self.assertIsNone(self.a.sync_key())

    def test_share_follows_name_and_pin_and_is_opt_in(self):
        actions=[]
        s=photo_share.ShareController(self.root/"runtime",self.root/"status",actions.append)
        s.reconcile(False)
        self.assertEqual(actions,[])
        s.reconcile(True,"David's Office","192.168.4.21","1234")
        self.assertEqual(actions,["start"])
        first=photo_share.read_runtime(s.control)
        self.assertEqual(first["alias"],"david-s-office-photos.local")
        self.assertEqual(s.control.stat().st_mode&0o777,0o600)
        s.reconcile(True,"David's Office","192.168.4.21","1234")
        self.assertEqual(first,photo_share.read_runtime(s.control))
        s.reconcile(True,"Bedroom","192.168.4.21","5678")
        second=photo_share.read_runtime(s.control)
        self.assertEqual(second["alias"],"bedroom-photos.local")
        self.assertEqual(second["pin"],"5678")
        self.assertNotEqual(second["id"],first["id"])
        photo_share.atomic_runtime(s.status_dir/"service.json",{"state":"ready","id":second["id"]})
        self.assertEqual(s.status(True)["windows"],r"\\bedroom-photos.local\Photos")
        s.reconcile(False)
        self.assertFalse(s.control.exists())
        self.assertEqual(actions,["start","stop"])

    def test_importer_keeps_failed_originals_and_removes_success(self):
        importer=load_script("photo-share-importer")
        inbox=self.root/"inbox";inbox.mkdir()
        (inbox/"family.jpg").write_bytes(jpeg(1800,1200))
        self.assertFalse(importer.import_file(self.a,inbox,"family.jpg")[1])
        self.assertTrue((inbox/"family.jpg").exists())
        self.a.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,networkShareEnabled=True))
        self.assertTrue(importer.import_file(self.a,inbox,"family.jpg")[1])
        self.assertFalse((inbox/"family.jpg").exists())
        self.assertEqual(len(self.a.snapshot()["photos"]),1)
        (inbox/"invalid.jpg").write_bytes(b"invalid")
        self.assertFalse(importer.import_file(self.a,inbox,"invalid.jpg")[1])
        self.assertTrue((inbox/"invalid.jpg").exists())
