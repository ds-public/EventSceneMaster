"""T03 素材の依存解決、識別名、公開と同一性の受け入れテスト。"""

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave
import zlib

from event_scene_master.assets import AssetError
from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.storage import ProjectStore
from event_scene_master.validation import ContractError


def write_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def png(path, shade=0, side=16):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    path.parent.mkdir(parents=True, exist_ok=True)
    row = b"\0" + bytes([shade, 0, 0, 255]) * side
    path.write_bytes(b"\x89PNG\r\n\x1a\n" +
                     chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(row * side)) + chunk(b"IEND", b""))


def wav(path, value=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(struct.pack("<h", value) * 64)


def sprite(folder, atlas=False):
    source = folder / "Hero.json"
    data = {"type": "CompositeSprite", "formatVersion": 2, "elements": [
        {"id": "Root", "parentId": None, "image": "Body", "size": {"width": 16, "height": 16}},
    ]}
    if atlas:
        data.update(atlas_image="Hero_Atlas", atlas_rects="Hero_Atlas")
        png(folder / "Hero_Atlas.png", side=32)
        write_json(folder / "Hero_Atlas.json", {
            "type": "SpriteAtlas", "formatVersion": 1, "rects": [
                {"image": "Body", "x": 1, "y": 1, "width": 8, "height": 8},
                {"image": "Blink", "x": 12, "y": 1, "width": 8, "height": 8},
            ],
        })
    else:
        png(folder / "Elements/Body.png")
        png(folder / "Elements/Blink.png")
        png(folder / "Elements/Unused.png")
    write_json(source, data)
    write_json(folder / "Animations/Idle.json", {
        "type": "Animation", "formatVersion": 2,
        "tracks": [{"elementId": "Root", "image": [{"frame": 2, "value": "Blink"}]}],
    })
    return source


class T03(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.store = ProjectStore(self.root / "ゲーム")
        self.store.initialize(384, 216)
        self.token = self.store.start(os.getpid())["session"]

    def test_bundle_commit_local_only_and_reference_kind(self):
        source_root = self.root / "source"
        hero = sprite(source_root / "hero")
        effect = source_root / "sound/effect.wav"
        music = source_root / "music/theme.wav"
        wav(effect)
        wav(music, 100)
        extra = music.parent / "parameters/loop.txt"
        extra.parent.mkdir()
        extra.write_text("0 64", encoding="utf-8")
        packages = [("主人公", "SpriteMaster", hero, ()),
                    ("効果音", "RetroSoundMaster", effect, ()),
                    ("曲", "RetroMusicMaster", music, ("parameters/loop.txt",))]
        for key, producer, source, deps in packages:
            self.store.import_asset(self.token, key, producer, source, deps)
        with self.assertRaises(ContractError) as context:
            self.store.put_scene(self.token, SceneOriginal("不正", [
                CommandRow("ShowSprite", fields={"assetId": "効果音", "instanceName": "人物"}),
            ]))
            self.store.validate(self.token)
        self.assertEqual(context.exception.diagnostics[0].code, "asset_kind_mismatch")
        self.store.remove_scene(self.token, "不正")
        self.store.put_scene(self.token, SceneOriginal("開幕", [
            CommandRow("ShowSprite", fields={"assetId": "主人公", "instanceName": "人物"}),
            CommandRow("PlayAudio", fields={"kind": "bgm", "assetId": "曲"}),
        ]))
        manifest = self.store.assets_root / "EventSceneAssets.json"
        self.assertEqual(json.loads(manifest.read_bytes())["assets"], {})
        self.store.commit(self.token)
        self.store.end(self.token)
        source_root.rename(self.root / "制作元移動済み")
        snapshot = self.store.inspect()
        self.assertEqual(json.loads(manifest.read_bytes()), snapshot["assets"])
        paths = self.store.resolve_asset("主人公")
        self.assertEqual(Path(paths["path"]).name, "Hero.json")
        self.assertEqual({Path(path).name for path in paths["dependencies"]}, {"Idle.json", "Blink.png", "Body.png"})
        for key, *_ in packages:
            record = self.store.resolve_asset(key)
            for name in (record["path"], *record["dependencies"]):
                self.assertTrue(Path(name).is_relative_to(self.store.assets_root))
                self.assertTrue(Path(name).is_file())
        self.assertIsNotNone(self.store.validate())

    def test_identity_checks_animation_atlas_and_audio_dependencies(self):
        source = sprite(self.root / "original", atlas=True)
        candidate = self.root / "candidate"
        shutil.copytree(source.parent, candidate)
        self.store.import_asset(self.token, "立ち絵", "SpriteMaster", source)
        call = lambda: self.store.compare_asset("立ち絵", candidate / source.name, token=self.token)
        first = call()
        self.assertEqual(first["match"], "identical")
        self.assertTrue(first["fingerprint"].startswith("sha256:"))
        motion = candidate / "Animations/Idle.json"
        motion.write_text(motion.read_text().replace('"frame": 2', '"frame": 3'), encoding="utf-8")
        self.assertEqual(call()["match"], "different")
        shutil.copy2(source.parent / "Animations/Idle.json", motion)
        png(candidate / "Hero_Atlas.png", shade=17, side=32)
        self.assertEqual(call()["match"], "different")
        (candidate / "Hero_Atlas.png").unlink()
        self.assertEqual(call()["match"], "unverified")
        self.assertEqual(call()["reason"], "missing_asset_file")

        audio = self.root / "wav/a.wav"
        wav(audio)
        (audio.parent / "loop.txt").write_text("0 64", encoding="utf-8")
        self.store.import_asset(self.token, "曲", "RetroMusicMaster", audio, ("loop.txt",))
        new = self.root / "new"
        shutil.copytree(audio.parent, new)
        (new / "loop.txt").write_text("1 64", encoding="utf-8")
        self.assertEqual(self.store.compare_asset("曲", new / "a.wav", ("loop.txt",), self.token)["match"], "different")

    def test_bad_dependencies_and_collisions_leave_no_partial_registration(self):
        source = sprite(self.root / "source")
        (source.parent / "Elements/Blink.png").unlink()
        with self.assertRaisesRegex(AssetError, "依存ファイル"):
            self.store.import_asset(self.token, "欠落", "SpriteMaster", source)
        self.assertEqual(self.store.inspect(self.token)["assets"]["assets"], {})
        audio = self.root / "other/tone.wav"
        wav(audio)
        for bad in ("../secret.wav", "C:/secret.wav", "../\\secret.wav", "NUL.wav"):
            with self.subTest(bad=bad), self.assertRaises(AssetError) as context:
                self.store.import_asset(self.token, "危険", "RetroSoundMaster", audio, (bad,))
            self.assertEqual(context.exception.code, "invalid_asset_path")
        self.store.import_asset(self.token, "音", "RetroSoundMaster", audio)
        with self.assertRaises(AssetError) as context:
            self.store.import_asset(self.token, "音", "RetroMusicMaster", audio)
        self.assertEqual(context.exception.code, "duplicate_asset_id")
        self.store.commit(self.token)
        self.store.end(self.token)
        self.assertEqual(set(self.store.inspect()["assets"]["assets"]), {"音"})

    def test_publish_interruption_keeps_previous_manifest_and_recovers_projection(self):
        source = self.root / "tone.wav"
        wav(source)
        self.store.import_asset(self.token, "効果音", "RetroSoundMaster", source)
        path = self.store.assets_root / "EventSceneAssets.json"
        publish = self.store._publish

        def interrupt(*args):
            publish(*args)
            raise OSError("確定前の中断")

        with patch.object(self.store, "_publish", side_effect=interrupt), self.assertRaises(OSError):
            self.store.commit(self.token)
        self.assertEqual(json.loads(path.read_bytes())["assets"], {})
        self.assertIsNone(self.store.status()["revision"])
        with patch.object(self.store, "status", side_effect=OSError("確定後の中断")), self.assertRaises(OSError):
            self.store.commit(self.token)
        self.assertEqual(json.loads(path.read_bytes())["assets"], {})
        self.store.end(self.token)
        self.assertIn("効果音", self.store.inspect()["assets"]["assets"])
        self.assertIn("効果音", json.loads(path.read_bytes())["assets"])

    def test_cli_import_resolve_compare(self):
        source = self.root / "音.wav"
        wav(source)
        prefix = [sys.executable, "-m", "event_scene_master", "--project", str(self.store.root),
                  "--session", self.token]
        for command in (["asset-import", "音", "RetroSoundMaster", str(source)],
                        ["asset-resolve", "音"], ["asset-compare", "音", str(source)]):
            run = subprocess.run([*prefix, *command], capture_output=True, timeout=15, check=True)
            response = json.loads(run.stdout)
            self.assertTrue(response["ok"])
        self.assertEqual(response["result"]["match"], "identical")

    @unittest.skipUnless(os.environ.get("EVENT_SCENE_MASTER_T03_EXPORTS"), "実物素材のパスを指定してください")
    def test_real_producer_exports(self):
        exports = Path(os.environ["EVENT_SCENE_MASTER_T03_EXPORTS"])
        packages = [("要素", "SpriteMaster", "elements/Character/Character.json"),
                    ("アトラス", "SpriteMaster", "atlas/Character/Character.json"),
                    ("効果音", "RetroSoundMaster", "pickup.wav"),
                    ("楽曲", "RetroMusicMaster", "requiem.ogg")]
        expected = {}
        for key, producer, relative in packages:
            copied = self.store.import_asset(self.token, key, producer, exports / relative)
            expected[key] = (exports / relative).read_bytes()
            if producer == "SpriteMaster":
                self.assertTrue(any("Animations/" in path for path in copied["dependencies"]))
        self.store.commit(self.token)
        self.store.end(self.token)
        for key, _, relative in packages:
            result = self.store.resolve_asset(key)
            self.assertEqual(Path(result["path"]).read_bytes(), expected[key])
            self.assertEqual(self.store.compare_asset(key, exports / relative)["match"], "identical")


if __name__ == "__main__":
    unittest.main()
