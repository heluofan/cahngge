"""CPU regression tests: no third-party voice checkpoint or GPU required."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

from backend.rvc_guard import HOP, SR, corrected_f0, patch_pcm, plan_pitch, repair_chunk_clicks
from scripts import infer_mutsumi_rvc as cli


def vowel(hz):
    phase = np.cumsum(np.repeat(np.broadcast_to(hz, 100), HOP)) * (2 * np.pi / SR)
    return .2 * np.sin(phase) + .08 * np.sin(3*phase) + .05 * np.sin(2*phase)


class PitchTests(unittest.TestCase):
    def test_competing_harmony_only_when_lead_has_independent_partials(self):
        raw = np.full(100, 525.)
        raw[30:64] = 350.
        expected = raw == 350
        audio = vowel(525.) + .35 * vowel(350.)
        plan = plan_pitch(raw, audio)
        np.testing.assert_array_equal(plan.slips, expected)
        np.testing.assert_allclose(plan.hz, 525., atol=5)
        # A real down-step (including energy at the shared 1050 Hz) must stay.
        self.assertFalse(plan_pitch(raw, vowel(raw)).changed.any())
        self.assertFalse(plan_pitch(raw, .35 * vowel(525.) + vowel(350.)).changed.any())

    def test_one_sided_attack_with_isolated_correct_frame(self):
        raw = np.full(100, 525.)
        raw[:20] = 0
        raw[20:67] = 350
        raw[29] = raw[33] = raw[34] = 525
        audio = vowel(525.) + .35 * vowel(350.)
        plan = plan_pitch(raw, audio)
        np.testing.assert_array_equal(plan.slips, raw == 350.)

    def test_short_octave_error_not_a_real_octave_or_vibrato(self):
        raw = np.full(100, 440.)
        raw[55:60] = 220.
        np.testing.assert_array_equal(plan_pitch(raw, vowel(440.)).slips, raw == 220.)
        self.assertFalse(plan_pitch(raw, vowel(raw)).changed.any())
        raw[50:80] = 220.
        self.assertFalse(plan_pitch(raw, vowel(440.)).changed.any())
        vibrato = 440 + 18*np.sin(np.arange(100) * .33)
        self.assertFalse(plan_pitch(vibrato, vowel(vibrato)).changed.any())

    def test_no_pitched_breath_and_no_vowel_gate(self):
        raw = np.full(100, 440.)
        raw[20:22] = raw[40:58] = raw[65:88] = 0
        audio = vowel(440.)
        noise = np.random.default_rng(8).normal(0, .12, len(audio))
        audio[:35*HOP] = noise[:35*HOP]
        audio[40*HOP:58*HOP] = noise[40*HOP:58*HOP]
        plan = plan_pitch(raw, audio)
        self.assertTrue(plan.unvoiced[42:56].all())
        self.assertFalse(plan.changed[:40].any())
        self.assertFalse(plan.changed[58:].any())
        self.assertFalse(plan_pitch(raw, np.zeros_like(audio)).changed.any())
        self.assertFalse(plan_pitch(raw, vowel(72.)).changed.any())

    def test_conditioning_padded_transpose_once_no_mutation(self):
        raw = np.full(100, 525.)
        raw[11:14] = 350
        raw[35:43] = 0
        audio = vowel(525.)
        audio[35*HOP:43*HOP] = np.random.default_rng(4).normal(0, .2, 8*HOP)
        plan = plan_pitch(raw, audio, pad_frames=5)
        original = (np.full(100, 88, np.int32), np.full(100, 262.5))
        coarse, fine = corrected_f0(original, plan, -12, 5)
        self.assertAlmostEqual(fine[12], 262.5, delta=3.)
        self.assertEqual(coarse[12], round(1 + 254*np.log((700 + fine[12])/750)/np.log(1800/750)))
        self.assertEqual((coarse[38], fine[38]), (1, 0))
        untouched = ~np.pad(plan.changed, 5)
        np.testing.assert_array_equal(coarse[untouched], original[0][untouched])
        np.testing.assert_array_equal(fine[untouched], original[1][untouched])
        self.assertEqual(original[1][38], 262.5)

    def test_crossfade_is_local_in_output_sample_clock(self):
        mask = np.zeros(100, bool)
        mask[25:28] = mask[29:30] = True
        for rate in (40000, 44100):
            a = np.full(rate, -30000, np.int16)
            b = np.full(rate, 30000, np.int16)
            out = patch_pcm(a, b, mask, rate)
            np.testing.assert_array_equal(out[:round(rate*.24)], a[:round(rate*.24)])
            np.testing.assert_array_equal(out[round(rate*.31):], a[round(rate*.31):])
            self.assertTrue((out[round(rate*.25):round(rate*.30)] == 30000).all())
            self.assertLess(np.abs(np.diff(out.astype(int))).max(), 300)

    def test_antiphase_candidate_does_not_null_the_vowel(self):
        audio = np.rint(12000*np.sin(2*np.pi*np.arange(40000)/100)).astype(np.int16)
        changed = np.zeros(100, bool)
        changed[50:54] = True
        out = patch_pcm(audio, -audio, changed, 40000)
        np.testing.assert_array_equal(out, audio)


class ChunkClickTests(unittest.TestCase):
    def test_click_suppression_has_sub_millisecond_support(self):
        # Same 500 Hz vowel, but the right chunk restarts out of phase.
        x = np.rint(26000 * np.cos(2*np.pi*np.arange(8000)/80)).astype(np.int16)
        x[4000:] *= -1
        source = x.copy()
        y = repair_chunk_clicks(x, [(4000, 500.)], 40000)
        np.testing.assert_array_equal(x, source)
        np.testing.assert_array_equal(y[:3980], x[:3980])
        np.testing.assert_array_equal(y[4020:], x[4020:])
        self.assertLess(np.max(abs(np.diff(y.astype(float)))), 6000)
        self.assertLessEqual(np.max(abs(y.astype(float))), 26000)

        def high_band(samples):
            window = samples[3600:4400] * np.hanning(800)
            return np.sum(np.abs(np.fft.rfft(window)[160:])**2)

        self.assertLess(high_band(y), .01 * high_band(x))

    def test_no_search_outside_joins_or_changes_to_attacks(self):
        x = np.rint(12000 * np.cos(2*np.pi*np.arange(8000)/80)).astype(np.int16)
        self.assertIs(repair_chunk_clicks(x, [(4000, 500.)], 40000), x)
        x[4000:] *= -1
        for joins in ([], [(2500, 500.)], [(4000, 0.)], [(4000, 180.)], [(5, 500.)]):
            self.assertIs(repair_chunk_clicks(x, joins, 40000), x)
        x[:4000] = 0
        self.assertIs(repair_chunk_clicks(x, [(4000, 500.)], 40000), x)


class CliTests(unittest.TestCase):
    def render(self, raw, *flags, seam=False):
        # Reproduce the pinned pipeline's destructive interpolation and a
        # dropped frame at the first chunk boundary. No model code in CI.
        renders = []

        class Detector:
            def __init__(self, *args, **kwargs):
                pass

            def infer_from_audio(self, samples, thred):
                return np.pad(raw, 5, mode="reflect")

        class Pipeline:
            device, is_half = "cpu", False
            window, t_pad, t_pad_tgt = HOP, 5*HOP, 5*400

            def __init__(self, *args):
                pass

            def get_f0(self, x, n, key, method):
                detector = getattr(self, "model_rmvpe", Detector())
                hz = detector.infer_from_audio(x, thred=.03)
                uv = hz == 0
                hz[uv] = np.interp(np.flatnonzero(uv), np.flatnonzero(~uv), hz[~uv])
                return np.full(n, 90, np.int32), hz * 2**(key / 12)

            def vc(self, model, net, sid, x, pitch, fine):
                # Make even the untouched samples differ on a second run.
                pcm = np.repeat(fine[0] + 100*len(renders), 400).astype(np.int16)
                if seam:
                    phase = np.arange(len(pcm)) * (2 * np.pi / 80)
                    pcm = np.rint((12000 if self.drop else -12000) * np.cos(phase)).astype(np.int16)
                return pcm[:-400] if self.drop else pcm

            def pipeline(self, model, net, sid, audio, times, key, method, *args):
                x = np.pad(audio, self.t_pad, mode="reflect")
                coarse, fine = self.get_f0(x, len(x)//HOP, key, method)
                renders.append((coarse, fine))
                parts = []
                for i, j in [(0, 50), (50, 100)]:
                    self.drop = i == 0
                    chunk = self.vc(model, net, sid, x, coarse[None, i:j+10], fine[None, i:j+10])
                    parts.append(chunk[2000:-2000])
                return np.r_[parts[0], parts[1]]

        torch = SimpleNamespace(
            get_rng_state=lambda: None, set_rng_state=lambda _: None,
            random=SimpleNamespace(fork_rng=lambda devices: nullcontext()),
        )
        modules = {
            "torch": torch, "infer.rmvpe": SimpleNamespace(RMVPE=Detector),
            "infer.vc.pipeline": SimpleNamespace(Pipeline=Pipeline),
            "infer.audio": SimpleNamespace(load_audio=lambda *a: vowel(525.)),
            "infer.hubert": SimpleNamespace(load_hubert_model=lambda *a: None),
        }
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)/"out.wav"
            argv = ["cli", "--model", __file__, "--input", __file__, "--index", __file__,
                    "--index-rate", "0", "--output", str(out), *flags]
            with (
                patch.dict(sys.modules, modules), patch.dict(os.environ, rmvpe_root=folder),
                patch.object(sys, "argv", argv), patch.object(cli, "prepare_runtime_assets"),
                patch.object(cli, "build_config", return_value=cli.InferConfig("cpu", False)),
                patch.object(cli, "load_rvc_net", return_value=(None, 40000, 1, "v2", 1)),
            ):
                cli.run_inference(cli.parse_args())
            data, sr = sf.read(out, dtype="int16")
            self.assertEqual(sr, 40000)
            return data, renders

    def test_real_entry_baseline_replay_and_chunk_clock(self):
        raw = np.full(100, 525.)
        raw[65:69] = 350
        original, control = self.render(raw, "--no-artifact-guard")
        repaired, guarded = self.render(raw)
        self.assertEqual((len(control), len(guarded)), (1, 2))
        np.testing.assert_array_equal(control[0][1], guarded[0][1])
        np.testing.assert_array_equal(original[:25200], repaired[:25200])
        np.testing.assert_array_equal(original[27600:], repaired[27600:])
        self.assertTrue(np.all(repaired[25600:26800] > 700))
        np.testing.assert_array_equal(self.render(raw, "--f0-method", "pm")[0], original)

    def test_known_join_uses_actual_chunk_length_even_without_f0_edits(self):
        raw = np.full(100, 500.)
        original, _ = self.render(raw, "--no-artifact-guard", seam=True)
        repaired, renders = self.render(raw, seam=True)
        self.assertEqual(len(renders), 1)
        # HuBERT dropped one frame: this join is at 490 not 500 ms.
        cut = 49 * 400
        self.assertGreater(abs(int(original[cut]) - int(original[cut-1])), 20000)
        self.assertLess(abs(int(repaired[cut]) - int(repaired[cut-1])), 500)
        np.testing.assert_array_equal(original[:cut-20], repaired[:cut-20])
        np.testing.assert_array_equal(original[cut+20:], repaired[cut+20:])
        # A pitch change across the cut is not a steady high note.
        raw[50:] = 650.
        np.testing.assert_array_equal(self.render(raw, seam=True)[0], original)

    def test_clean_input_no_replay(self):
        raw = np.full(100, 525.)
        cleaned, renders = self.render(raw)
        self.assertEqual(len(renders), 1)
        np.testing.assert_array_equal(cleaned, self.render(raw, "--no-artifact-guard")[0])


class ApiTests(unittest.TestCase):
    def test_conversion_form_to_rvc_process(self):
        # Keep the real multipart endpoint, job, FFmpeg prep and export.
        # Only the GPU worker and model availability checks are substituted.
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
            "DATA_DIR": root, "WORKSPACE_ROOT": root, "API_TOKEN": "local-test",
        }):
            from backend import app as server

            audio = Path(root)/"input.wav"
            sf.write(audio, vowel(440.), SR)
            execute = server.run_command
            commands = []

            def intercept(job_id, command, **kwargs):
                if Path(command[1]).name != "infer_mutsumi_rvc.py":
                    return execute(job_id, command, **kwargs)
                commands.append(command)
                # Write a stub vocal to exercise the real output checks.
                Path(command[command.index("--output")+1]).write_bytes(audio.read_bytes())

            with (
                patch.multiple(server, run_command=intercept,
                               rvc_model_ready=lambda: True, rvc_runtime_ready=lambda: True,
                               get_gpu_info=lambda: {}, JOBS={}, API_TOKEN="local-test",
                               WORKSPACE_ROOT=Path(root), JOBS_DIR=Path(root)),
                TestClient(server.app) as client,
            ):
                for form, enabled in [({}, True), ({"artifact_guard": "false"}, False),
                                      ({"f0_method": "fcpe"}, False)]:
                    response = client.post(
                        "/api/convert", files={"file": ("input.wav", audio.read_bytes())},
                        headers={"Authorization": "Bearer local-test"},
                        data={"source_is_vocal": "true", "rights_confirmed": "true",
                              "output_dir": ".", "output_format": "wav", **form},
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    job = server.JOBS[response.json()["job_id"]]
                    self.assertEqual(job["status"], "completed", job.get("error"))
                    self.assertIs(job["artifact_guard"], enabled)
                    cmd = commands[-1]
                    self.assertIn("--artifact-guard" if enabled else "--no-artifact-guard", cmd)
                    for flag, value in [("--index-rate", "0.55"), ("--protect", "0.4"),
                                        ("--pitch", "0"), ("--rms-mix-rate", "0.25")]:
                        self.assertEqual(cmd[cmd.index(flag)+1], value)
                    self.assertNotIn("styled_vocal", job["artifact_paths"])


if __name__ == "__main__":
    unittest.main()
