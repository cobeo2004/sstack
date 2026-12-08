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


class ReviewRound1(unittest.TestCase):
    """review-1 I1-I3 and the JSON/YAML nit."""
    SECRET = 'synthetic-' + 'secret-value'

    def test_role_prefix_extract_scrubbed(self):  # I1
        line = 'APP_' + 'SECRET=' + self.SECRET
        session = M.Session('pi', 's', None, '2026-12-01', [('user', line)])
        out = M.extract_text([(session, [('user', line), ('assistant', 'MY_API_' + 'KEY=' + self.SECRET + '\nok')])])
        self.assertNotIn(self.SECRET, out)
        self.assertIn('user: APP_SECRET=[REDACTED:env-secret]', out)
        self.assertIn('assistant: MY_API_KEY=[REDACTED:env-secret]\nok', out)

    def test_quoted_values_redacted_whole(self):  # I2
        for text, want in (('APP_' + 'SECRET="one two three"', 'APP_SECRET=[REDACTED:env-secret]'),
                           ("export DB_" + "PASSWORD='a b c' # tail", 'export DB_PASSWORD=[REDACTED:env-secret] # tail'),
                           ('APP_' + 'TOKEN="unterminated value here', 'APP_TOKEN=[REDACTED:env-secret]'),
                           ('X_' + 'KEY="a \\" quote" next', 'X_KEY=[REDACTED:env-secret] next')):
            with self.subTest(text):
                self.assertEqual(M.scrub(text), (want, {'env-secret': 1}))

    def test_json_and_yaml_forms(self):  # nit
        key = 'sk-' + 'q' * 48
        cases = (('{"OPENAI_API_' + 'KEY": "' + key + '", "n": 1}', '{"OPENAI_API_KEY": [REDACTED:env-secret], "n": 1}'),
                 ('password' + ': hunter2', 'password: [REDACTED:env-secret]'),
                 ('  db_' + 'password: "two words"', '  db_password: [REDACTED:env-secret]'),
                 ('"Authorization": "' + 'Bearer ' + 'tok.abc.def"', '"Authorization": "Bearer [REDACTED:bearer-token]"'))
        for text, want in cases:
            with self.subTest(text):
                self.assertEqual(M.scrub(text)[0], want)
        for near in ('{"name": "value"}', 'PATH=/usr/bin', 'host: example.com', 'see the monkey run'):
            with self.subTest(near):
                self.assertEqual(M.scrub(near), (near, {}))

    def test_adversarial_input_linear(self):  # I3: was > 3 s for 300 KB
        import time
        for text in ('X' + 'KEY' * 100000, '"' + 'KEY' * 100000, '"a_key" ' * 40000, 'A_KEY=' * 50000,
                     ('x' * 127 + '_TOKEN ') * 2200 + '=', '\n'.join(['MY_SECRET'] * 30000)):
            started = time.monotonic()
            M.scrub(text)
            self.assertLess(time.monotonic() - started, 1.0, text[:20])


class ReviewRound2(unittest.TestCase):
    """review-2 Sol 1 / Opus F2: per-form value rules for env-secret."""

    def test_env_form_takes_whole_unquoted_run(self):  # Sol 1
        for text, want in (('APP_' + 'SECRET=a,suffix', 'APP_SECRET=[REDACTED:env-secret]'),
                           ('APP_' + 'SECRET=,whole', 'APP_SECRET=[REDACTED:env-secret]'),
                           ('APP_' + 'SECRET=a]suffix tail', 'APP_SECRET=[REDACTED:env-secret] tail'),
                           ('APP_' + 'SECRET=a}b;c', 'APP_SECRET=[REDACTED:env-secret]')):
            with self.subTest(text):
                self.assertEqual(M.scrub(text), (want, {'env-secret': 1}))

    def test_json_form_keeps_punctuation_terminators(self):
        text = '{"API_' + 'KEY": abc, "n": [1]}'
        self.assertEqual(M.scrub(text)[0], '{"API_KEY": [REDACTED:env-secret], "n": [1]}')

    def test_yaml_form_last_token_and_name_boundary(self):  # Opus F2
        for text, want in (('password' + ': hunter2', 'password: [REDACTED:env-secret]'),
                           ('api_' + 'key: sk-x', 'api_key: [REDACTED:env-secret]'),
                           ('GITHUB_' + 'TOKEN: x  # ci', 'GITHUB_TOKEN: [REDACTED:env-secret]  # ci'),
                           ('- api_' + 'key: x', '- api_key: [REDACTED:env-secret]'),
                           ('  db_' + 'password: "two words"', '  db_password: [REDACTED:env-secret]')):
            with self.subTest(text):
                self.assertEqual(M.scrub(text), (want, {'env-secret': 1}))
        for prose in ('Monkey: banana', 'Monkey: banana is yellow', 'Keyboard: mechanical',
                      'Key: the main point is X', 'Tokens: we used 4k tokens', 'Secrets: none were found',
                      'turkey: roast'):
            with self.subTest(prose):
                self.assertEqual(M.scrub(prose), (prose, {}))

    def test_adversarial_input_linear(self):
        import time
        for text in ('A_KEY: ' + 'x' * 300000 + ' y', 'A_KEY: ' + 'x ' * 150000, ('- a_key: x#' * 30000),
                     'A_KEY=' + ',' * 300000, '{"A_KEY": ' + 'x' * 300000):
            started = time.monotonic()
            M.scrub(text)
            self.assertLess(time.monotonic() - started, 1.0, text[:20])


if __name__ == '__main__':
    unittest.main()


class ReviewThree(unittest.TestCase):
    """review-3 (Sol 1, 2): a token rule's partial redaction and CRLF line ends must not shield a value."""

    def test_partly_redacted_value_redacted_whole(self):
        out, _ = M.scrub('APP_SECRET=' + 'gh' + 'p_' + 'A' * 36 + ',private-suffix')
        self.assertEqual(out, 'APP_SECRET=[REDACTED:env-secret]')

    def test_crlf_yaml_value_redacted(self):
        out, _ = M.scrub('settings:\r\nAPI_KEY: hunter2\r\nnext: text')
        self.assertNotIn('hunter2', out)
        self.assertIn('next: text', out)
