"""Fault injection for soundtrack checks using real FFmpeg decode and encode."""
import hashlib
from pathlib import Path
import tempfile
import unittest
import wave

import numpy as np

from music_checks import audit_export, audit_mix
from production_tools import save
from runtime_support import run
from workflow_checks import export_sound_check, sound_check


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MusicChecksTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def tone(self, name, amplitude, gap=None):
        time = np.arange(48000 * 12) / 48000
        data = np.round(32767 * amplitude * np.sin(2 * np.pi * 440 * time)).astype("<i2")
        if gap:
            data[round(gap[0]*48000):round(gap[1]*48000)] = 0
        path = self.root / (name + ".wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            # Channel energy is correct even for opposite phase.
            wav.writeframes(np.column_stack((data, -data)).tobytes())
        return path

    def track(self, name, role, amplitude, at=0, duration=12, gap=None):
        path = self.tone(name, amplitude, gap)
        return dict(id=name, role=role, file=path.name, sha256=sha(path),
                    at=at, duration=duration)

    def plan(self, *tracks, design=None):
        return dict(duration=12, tracks=list(tracks), sound_design=design or [
            dict(unit_id="N1", kind="bgm", start=0, end=12)])

    def test_music_near_speech_after_mix_gain_and_opener_policy(self):
        voice = self.track("voice", "narration", .25)
        music = self.track("score", "music", .25)
        music["gain_db"] = -12
        report = audit_mix(self.plan(voice, music), {"music_checks": {"opening_seconds": 3}}, [], self.root)
        self.assertFalse(report["issues"])
        warning, = [w for w in report["warnings"] if w["code"] == "music_near_speech"]
        self.assertEqual((warning["start"], warning["end"]), (0, 3))
        self.assertEqual(warning["music_tracks"], ["score"])
        self.assertAlmostEqual(warning["margin_db"], 12, delta=.03)

    def test_actual_gap_blocks_but_dry_exception_passes(self):
        voice = self.track("voice", "narration", .25)
        music = self.track("score", "music", .02, gap=(4, 6))
        report = audit_mix(self.plan(voice, music), {}, [], self.root)
        issue, = report["issues"]
        self.assertEqual((issue["code"], issue["start"], issue["end"]), ("missing_music_signal", 4, 6))
        design = [dict(unit_id=f"N{i}", kind=kind, start=a, end=b)
                  for i, (kind, a, b) in enumerate([("bgm", 0, 4), ("dry", 4, 6), ("bgm", 6, 12)])]
        report = audit_mix(self.plan(voice, music, design=design), {}, [], self.root)
        self.assertFalse(report["issues"])
        self.assertTrue(any(row["reason"] == "有意干声或环境承托" for row in report["listening_ranges"]))

    def test_transition_measures_waveform_sum(self):
        bed = self.track("bed", "music", .05)
        overlay = self.track("overlay", "music", .12, at=5, duration=3)
        report = audit_mix(self.plan(bed, overlay), {}, [], self.root)
        initial = next(w for w in report["warnings"] if w["code"] == "music_transition_jump" and w["location"] == 5)
        self.assertGreater(initial["delta_db"], 10)
        self.assertIn("overlay", initial["music_tracks"])

    def encode(self, audio, name):
        video = self.root / name
        run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
             "color=s=64x64:r=10:d=12", "-i", str(audio), "-c:v", "libx264",
             "-c:a", "aac", str(video)], check=True)
        return video

    def test_encoded_original_transition_reports_level_and_source_uncertainty(self):
        before = self.tone("before", .02)
        after = self.tone("after", .25)
        master = self.root / "jump.wav"
        run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(before), "-i", str(after),
             "-filter_complex", "[0:a]atrim=duration=6[a];[1:a]atrim=duration=6[b];[a][b]concat=v=0:a=1",
             str(master)], check=True)
        video = self.encode(master, "jump.mp4")
        event = dict(kind="original", id="OR1", at=6, duration=3)
        plan = self.plan(design=[dict(unit_id="N1", kind="dry", start=0, end=6)])
        result = audit_export(plan, {}, [event], video)
        jump, = result["warnings"]
        self.assertEqual((jump["location"], jump["original_events"], jump["measurement"]),
                         (6, ["OR1"], "mixed_export"))
        self.assertGreater(jump["delta_db"], 18)
        music = audit_mix(plan, {}, [event], self.root)
        self.assertTrue(any("待试听确认" in row.get("source_assessment", "") for row in music["listening_ranges"]))

    def test_adopted_original_stems_match_before_attributing(self):
        voice = self.tone("dialogue", .2)
        bed = self.tone("background", .15)
        combined = self.root / "separable.mka"
        run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(voice), "-i", str(bed),
             "-filter_complex", "[0:a][1:a]amix=inputs=2:normalize=0[mix]",
             "-map", "[mix]", "-map", "0:a", "-map", "1:a", "-c:a", "pcm_s24le", str(combined)], check=True)
        track = dict(id="original", role="original", original_id="OR1", at=6, duration=3,
                     file=combined.name, stream_index=0,
                     source_components=dict(dialogue_stream_index=1, background_stream_index=2))
        report = audit_mix(self.plan(track), {}, [dict(kind="original", id="OR1", at=6, duration=3)], self.root)
        self.assertEqual(report["original_components"]["OR1"]["status"], "matched")
        warning, = report["warnings"]
        self.assertEqual((warning["code"], warning["start"], warning["end"]),
                         ("original_background_near_dialogue", 6, 9))

    def test_sound_workflow_and_export_binding(self):
        voice = self.track("voice", "narration", .25)
        voice["unit_id"] = "N1"
        music = self.track("score", "music", .03)
        license_path = self.root / "license.txt"
        license_path.write_text("Test license")
        music["license"] = dict.fromkeys(("title", "source", "scope", "attribution", "verified_by", "verified_at"), "fixture")
        music["license"].update(evidence=license_path.name, sha256=sha(license_path))
        plan = self.plan(voice, music)
        plan["sound_design"][0]["track_ids"] = [music["id"]]
        save(self.root / "plan.json", plan)
        save(self.root / "units.json", [dict(id="N1", text="测试")])
        save(self.root / "voice.json", dict(segments=[dict(id="N1", file=voice["file"], text="测试",
             eligible=True, sha256=voice["sha256"], duration_seconds=12)]))
        master = self.root / "master.wav"
        from production_tools import _build_mix
        _build_mix(self.root / "plan.json", master, self.root)
        spec = dict(episode_directory="records", mix=master.name, voice_manifest="voice.json",
                    narration_units="units.json", sound_policy=dict(plan="plan.json", receipt=master.name+".receipt.json"))
        self.assertEqual(sound_check(spec, self.root, master=True)["result"], "pass")
        video = self.encode(master, "export.mp4")
        receipt = video.with_suffix(".render.json")
        save(receipt, dict(video_sha256=sha(video), mix_sha256=sha(master)))
        final = export_sound_check(spec, self.root, video)
        self.assertEqual(final["video_sha256"], sha(video))
        self.assertTrue(final["review_required"])
        with video.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "渲染凭据"):
            export_sound_check(spec, self.root, video)


if __name__ == "__main__":
    unittest.main()
