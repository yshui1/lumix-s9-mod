import unittest

try:
    import numpy as np
except ImportError:  # analysis helpers need numpy (temp venv)
    np = None

if np is not None:
    from experimental_gyro_untested import calibration_fit as cf


@unittest.skipIf(np is None, "numpy not installed")
class CalibrationFitTests(unittest.TestCase):
    fps = 30.0

    def test_integrate_constant_rate(self):
        raw = np.tile([1e6, -2e6, 3e6], (1000, 1)).astype(float)  # 2 s of samples
        rr = cf.integrate_per_frame(raw, t0=0.5, fps=self.fps, n_pairs=90)
        ok = np.isfinite(rr).all(1)
        # frames fully inside [0.499, 2.499] are covered
        self.assertTrue(ok[16] and ok[70] and not ok[10] and not ok[80])
        np.testing.assert_allclose(rr[ok], np.tile([1e6, -2e6, 3e6], (ok.sum(), 1)), rtol=1e-9)

    def test_offset_search_recovers_synthetic_offset(self):
        rng = np.random.default_rng(3)
        n = 2500
        t = np.arange(n) * cf.STEP_S
        raw = np.column_stack([3e7 * np.sin(2 * np.pi * f * t + p)
                               for f, p in ((0.7, 0), (1.3, 1), (0.4, 2))])
        raw += rng.normal(0, 1e5, raw.shape)
        true_c = 3.25
        n_pairs = int(12 * self.fps)
        rates = cf.integrate_per_frame(raw, true_c, self.fps, n_pairs)
        M = np.array([[0, 0, 1.0], [1.0, 0, 0], [0, -1.0, 0]]) * 1e-6
        opt = rates @ M.T
        opt = np.nan_to_num(opt) + rng.normal(0, 0.05, opt.shape)
        best, _ = cf.search_offset(raw, 0.0, opt, self.fps, 2.0, 5.0, 0.01)
        self.assertAlmostEqual(best[0], true_c, delta=0.011)
        rr = cf.integrate_per_frame(raw, best[0], self.fps, n_pairs)
        coef, r2, _, _ = cf.fit(rr, opt)
        np.testing.assert_allclose(coef[:3].T * 1e6, M * 1e6, atol=0.05)
        self.assertTrue((r2 > 0.95).all())


if __name__ == "__main__":
    unittest.main()
