"""Тесты заглушки адаптера электроэнергии."""

from __future__ import annotations

import unittest

from meter_readings.models import Service, SubmitStatus
from meter_readings.providers.electricity import ElectricityProvider


class ElectricityProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_last_returns_empty_without_network(self) -> None:
        provider = ElectricityProvider("0000000002")
        self.assertEqual(await provider.fetch_last(), {})

    async def test_submit_returns_unavailable_without_network(self) -> None:
        provider = ElectricityProvider("0000000002")
        result = await provider.submit({})
        self.assertEqual(result.service, Service.ELECTRICITY)
        self.assertEqual(result.status, SubmitStatus.UNAVAILABLE)
        self.assertIn("временно недоступна", result.message)


if __name__ == "__main__":
    unittest.main()
