from bandi.selfdev.review import ReviewReport


def test_review_summary_without_tests():
    report = ReviewReport(root=".", generated_at="now", findings=[], tests=[])
    assert report.summary == "审查通过：0 条提示，未运行测试"
