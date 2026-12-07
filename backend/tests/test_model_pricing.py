"""模型定价的折算口径：上游美元价 → 平台点数。

建议价是运营填价时的起点，算法错了会让整张表都错一个数量级，所以把
系数、取整和缺字段的兜底都钉在测试里。
"""
import unittest

from app.services.model_pricing import (
    POINTS_PER_USD_MILLION,
    suggest_prices,
    usd_to_points_per_million,
)


class UsdToPointsTest(unittest.TestCase):
    def test_coefficient_is_documented_as_two_thousand_one_hundred_sixty(self):
        # 1 点 ≈ ¥0.01，点价 = 上游成本 × 3，汇率 7.2 ⇒ 2160 点 / 美元·百万
        self.assertEqual(float(POINTS_PER_USD_MILLION), 2160.0)

    def test_rounds_up_to_ten_points(self):
        # 0.15 × 2160 = 324 → 330；0.6 × 2160 = 1296 → 1300
        self.assertEqual(usd_to_points_per_million(0.15), 330)
        self.assertEqual(usd_to_points_per_million(0.6), 1300)
        # 0.021 × 2160 = 45.36 → 50
        self.assertEqual(usd_to_points_per_million(0.021), 50)

    def test_missing_or_non_positive_price_is_not_guessed(self):
        self.assertIsNone(usd_to_points_per_million(None))
        self.assertIsNone(usd_to_points_per_million(0))
        self.assertIsNone(usd_to_points_per_million(-1))

    def test_tiny_price_still_gets_a_floor(self):
        self.assertEqual(usd_to_points_per_million(0.0001), 10)


class SuggestPricesTest(unittest.TestCase):
    def test_deepseek_flash_like_prices(self):
        prices = suggest_prices(0.15, 0.6)
        self.assertEqual(
            prices,
            {
                # 起扣按一轮 6k token 系统提示折算：330 × 0.006 = 1.98 → 2
                "points_per_call": 2,
                "points_per_million_input_tokens": 330,
                "points_per_million_output_tokens": 1300,
            },
        )

    def test_missing_output_assumes_three_times_input(self):
        prices = suggest_prices(0.5, None)
        self.assertEqual(prices["points_per_million_input_tokens"], 1080)
        self.assertEqual(prices["points_per_million_output_tokens"], 3240)

    def test_missing_input_reuses_output(self):
        prices = suggest_prices(None, 0.6)
        self.assertEqual(prices["points_per_million_input_tokens"], 1300)

    def test_no_upstream_price_means_no_suggestion(self):
        self.assertIsNone(suggest_prices(None, None))
        self.assertIsNone(suggest_prices(0, 0))


if __name__ == "__main__":
    unittest.main()
