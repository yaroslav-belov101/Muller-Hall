"""Opt-in real Redis integration; PostgreSQL concurrency is covered by the normal suite on PG."""
import concurrent.futures
import os
import time
from uuid import uuid4

from django.test import SimpleTestCase, override_settings
from operations import ratelimit


class RealRedisTests(SimpleTestCase):
    def setUp(self):
        self.url = os.getenv("MULLER_TEST_REDIS_URL")
        if not self.url:
            self.skipTest("Set MULLER_TEST_REDIS_URL to an isolated test Redis database.")
        self.prefix = "muller-ci:"+uuid4().hex

    def test_atomic_cross_thread_counter_and_expiration(self):
        with override_settings(RATELIMIT_REDIS_URL=self.url, RATELIMIT_PREFIX=self.prefix):
            key = "test"
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    values = list(pool.map(lambda _:ratelimit.hit(key,60), range(80)))
                self.assertEqual(sorted(values),list(range(1,81)))
                self.assertEqual(ratelimit.count(key,60),80)
                ttl=ratelimit.redis_client(self.url).pttl(ratelimit.redis_key(key))
                self.assertGreater(ttl,0)
                self.assertLessEqual(ttl,60000)
                ratelimit.reset(key)
                self.assertEqual(ratelimit.hit(key,1),1)
                time.sleep(1.15)
                self.assertEqual(ratelimit.count(key,1),0)
            finally:
                ratelimit.reset(key)
