

def test_the_test_quality_auditor_only_warns_about_added_tests():
    from dridh.executor.policy import test_quality_warnings

    def diff(path, *lines):
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n" + "".join(f"+{line}\n" for line in lines)

    assert test_quality_warnings(diff("tests/test_order.py", "def test_ok():", "    assert total(2) == 4")) == []
    assert test_quality_warnings(diff("src/order.py", "def total(n):", "    return n * 2")) == []  # not a test file
    found = test_quality_warnings(diff("tests/test_order.py", "def test_nothing():", "    total(2)"))
    assert found and "no assertion" in found[0]
    assert any("skipped" in w for w in test_quality_warnings(diff("tests/test_a.py", "@pytest.mark.skip", "def test_a():", "    assert f()")))
    assert any("always true" in w for w in test_quality_warnings(diff("tests/test_a.py", "def test_a():", "    assert True")))
    assert any("skipped" in w for w in test_quality_warnings(diff("web/cart.test.ts", "it.skip('adds', () => { expect(add()).toBe(1) })")))
