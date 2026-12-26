import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import nle_export
import qc_gate


class NleGateTests(unittest.TestCase):
    def test_subtitle_gate_has_no_render_dependency(self):
        self.assertEqual(qc_gate.GATES['nle_subtitles'][0], ('master',))
        self.assertIn('check_audio', qc_gate.GATES['mix_plan'][0])

    def test_export_can_verify_inputs_without_a_render(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'edl.json').write_text(json.dumps([{'at':0,'in':10,'out':12}]), encoding='utf-8')
            spec = dict(edl='edl.json', mix='mix.wav', subtitle='same-version.srt', fps='24')
            with (patch('nle_export.verify', return_value='receipt') as gate,
                  patch('nle_export.issue') as issue,
                  patch('film_checks.probe', return_value={'format':{'duration':2}}),
                  patch('qc_subtitles.verify', return_value=[{'status':'pass','evidence':'checked'}]) as sub):
                self.assertEqual(nle_export.verify_inputs(spec, root), 'receipt')
                self.assertEqual([x.args[2] for x in gate.call_args_list], ['check_audio','master','nle_subtitles'])
                self.assertEqual(issue.call_args.args[2], 'nle_subtitles')
                self.assertEqual(sub.call_args.args[2], root/'same-version.srt')

    def test_failed_audio_is_not_bypassed(self):
        with patch('nle_export.verify', side_effect=ValueError('check_audio failed')):
            with self.assertRaisesRegex(ValueError, 'check_audio failed'):
                nle_export.verify_inputs({}, Path.cwd())
