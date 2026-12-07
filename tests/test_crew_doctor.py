"""Doctor reports crew configuration and member errors."""
from unittest import mock
from helpers import TempEnv
import sstack_doctor as doctor
import sstack_config as config


class CrewDoctorTests(TempEnv):
    def test_r13_r30_invalid_member_warns_off_and_fails_on(self):
        self.write(self.home / '.sstack', 'crew/members/bad.md', '---\nharness: missing\n---\n')
        with mock.patch.dict('os.environ', {'SSTACK_CREW': '0'}):
            with self.assertRaises(doctor.Warn):
                doctor._crew(self.root)
        with mock.patch.dict('os.environ', {'SSTACK_CREW': '1', 'SSTACK_ADE': 'none'}):
            with self.assertRaises(config.ConfigError):
                doctor._crew(self.root)

    def test_r31_untrusted_setting_warns(self):
        self.repo_cfg('[crew]\nenabled = true\n')
        with mock.patch.dict('os.environ', {'SSTACK_CREW': '0'}):
            with self.assertRaisesRegex(doctor.Warn, 'ignored'):
                doctor._crew(self.root)
