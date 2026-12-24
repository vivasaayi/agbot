import time, unittest
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from bridge import binding, cookie


class BindingTest(unittest.TestCase):
    def test_bound(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        valid = dict(
            iss="https://atlas.test",
            aud="agbot-staging",
            sub="id",
            role="admin",
            amr=["mfa", "webauthn"],
            iat=now,
            exp=now + 45,
            auth_time=now,
        )
        config = dict(
            origin=valid["iss"],
            audience=valid["aud"],
            accounts={"id": dict(role="admin", email="owner@example.org")},
        )

        def check(email="owner@example.org", **changes):
            return binding(
                jwt.encode(valid | changes, key, algorithm="RS256"),
                key.public_key(),
                config,
                email,
            )

        self.assertEqual(check(), config["accounts"]["id"])
        for change in [
            dict(email="other@example.org"),
            dict(amr=["mfa"]),
            dict(role="reader"),
            dict(sub="other"),
            dict(iss="https://other.test"),
            dict(aud="mayyam-staging"),
            dict(aud=["agbot-staging", "other"]),
            dict(exp=now + 100),
            dict(auth_time=now + 10),
            dict(exp=now - 1),
        ]:
            with self.subTest(change=change), self.assertRaises(
                (ValueError, jwt.InvalidTokenError)
            ):
                check(**change)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            cookie("a=1; a=2", "a")
        self.assertEqual(cookie("other=123; a=xyz", "a"), "a=xyz")


if __name__ == "__main__":
    unittest.main()
