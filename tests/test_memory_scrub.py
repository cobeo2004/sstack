"""The secret scrub run on every extract before a model sees it (docs/spec/memory.md, R14, A7).
Every token here is synthetic and built by concatenation, so no secret-shaped literal sits in the repo."""
import unittest

import helpers  # noqa: F401  (puts lib/ on sys.path)
import sstack_memory as M

# rule → (text holding one secret, the secret itself, a near miss that must stay untouched)
CASES = {
    'aws-access-token': ('key ' + 'AK' + 'IA' + 'Q' * 16 + ' end', 'AK' + 'IA' + 'Q' * 16, 'key ' + 'AK' + 'IA' + 'q' * 16),
    'github-pat': ('t ' + 'gh' + 'p_' + 'a1' * 18, 'gh' + 'p_' + 'a1' * 18, 't ' + 'gh' + 'p_' + 'a' * 35),
    'github-fine-grained-pat': ('t ' + 'github' + '_pat_' + 'a' * 82, 'github' + '_pat_' + 'a' * 82,
                                't ' + 'github' + '_pat_' + 'a' * 81),
    'github-oauth': ('t ' + 'gh' + 'o_' + 'b2' * 18, 'gh' + 'o_' + 'b2' * 18, 't ' + 'gh' + 'o-' + 'b2' * 18),
    'gitlab-pat': ('t ' + 'gl' + 'pat-' + 'c' * 20, 'gl' + 'pat-' + 'c' * 20, 't ' + 'gl' + 'pat-' + 'c' * 19),
    'slack-bot-token': ('t ' + 'xo' + 'xb-' + '1' * 10 + '-' + '2' * 10 + 'abc', 'xo' + 'xb-' + '1' * 10 + '-' + '2' * 10 + 'abc',
                        't ' + 'xo' + 'xb-' + '123-456'),
    'slack-webhook-url': ('see https://' + 'hooks.slack' + '.com/services/' + 'A' * 44,
                          'hooks.slack' + '.com/services/' + 'A' * 44, 'see https://' + 'hooks.slack' + '.com/services/' + 'A' * 20),
    'stripe-access-token': ('t ' + 'sk' + '_live_' + 'd' * 24 + ' x', 'sk' + '_live_' + 'd' * 24, 't ' + 'sk' + '_fake_' + 'd' * 24),
    'private-key': ('-----BEGIN RSA ' + 'PRIVATE KEY-----\n' + 'M' * 64 + '\n-----END RSA ' + 'PRIVATE KEY-----',
                    'M' * 64, '-----BEGIN RSA ' + 'PRIVATE KEY-----\nshort\n-----END RSA ' + 'PRIVATE KEY-----'),
    'jwt': ('t ' + 'ey' + 'J' + 'a' * 20 + '.ey' + 'b' * 20 + '.' + 'c' * 20 + ' x', 'ey' + 'J' + 'a' * 20 + '.ey' + 'b' * 20,
            't ' + 'ey' + 'Jabc.eyJdef.ghi'),
    'anthropic-api-key': ('t ' + 'sk-ant-' + 'api03-' + 'e' * 93 + 'AA' + ' x', 'sk-ant-' + 'api03-' + 'e' * 93 + 'AA',
                          't ' + 'sk-ant-' + 'api03-' + 'e' * 92 + 'AA x'),
    'openai-api-key': ('t ' + 'sk-' + 'f' * 20 + 'T3Blbk' + 'FJ' + 'g' * 20 + ' x', 'sk-' + 'f' * 20 + 'T3Blbk' + 'FJ' + 'g' * 20,
                       't ' + 'sk-' + 'f' * 48 + ' x'),
    'gcp-api-key': ('t ' + 'AI' + 'za' + 'h' * 35 + ' x', 'AI' + 'za' + 'h' * 35, 't ' + 'AI' + 'za' + 'h' * 34),
    'npm-access-token': ('t ' + 'npm' + '_' + 'i' * 36 + ' x', 'npm' + '_' + 'i' * 36, 't ' + 'npm' + '_' + 'i' * 35),
    'huggingface-access-token': ('t ' + 'hf' + '_' + 'j' * 34 + ' x', 'hf' + '_' + 'j' * 34, 't ' + 'hf' + '_' + 'j' * 33),
    'env-secret': ('API_' + 'KEY=' + 'abc123def', 'abc123def', 'PATH=/usr/bin'),
    'url-password': ('clone https://user:' + 'pw' + 'Secret1@host/x', 'pwSecret1', 'clone https://host:8080/x'),
    'bearer-token': ('Authorization: ' + 'Bearer ' + 'tok.abc.def', 'tok.abc.def', 'Authorization: Basic dXNlcg'),
}


class Scrub(unittest.TestCase):
    def test_every_rule_has_a_case(self):
        self.assertEqual(sorted(CASES), sorted(name for name, _ in M.SCRUB_RULES))
        self.assertEqual(len(M.SCRUB_RULES), 18)

    def test_positive(self):
        for rule, (text, secret, _) in CASES.items():
            with self.subTest(rule):
                out, counts = M.scrub(text)
                self.assertNotIn(secret, out)
                self.assertIn(f'[REDACTED:{rule}]', out)
                self.assertEqual(counts, {rule: 1})

    def test_negative(self):
        for rule, (_, _, near) in CASES.items():
            with self.subTest(rule):
                self.assertEqual(M.scrub(near), (near, {}))

    def test_keeps_the_surroundings(self):
        out, _ = M.scrub('API_' + 'KEY=' + 'abc123def')
        self.assertEqual(out, 'API_KEY=[REDACTED:env-secret]')
        out, _ = M.scrub('t ' + 'sk' + '_live_' + 'd' * 24 + ' x')
        self.assertEqual(out, 't [REDACTED:stripe-access-token] x')

    def test_counts_several(self):
        token = 'gh' + 'p_' + 'a1' * 18
        out, counts = M.scrub(f'{token}\nexport DB_' + 'PASSWORD=' + 'hunter2\n' + token)
        self.assertEqual(counts, {'github-pat': 2, 'env-secret': 1})
        self.assertEqual(out.count('[REDACTED:'), 3)


if __name__ == '__main__':
    unittest.main()
