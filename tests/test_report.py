from concurrent.futures import ThreadPoolExecutor

from tg_streamfix.report import Report


def test_runs_at_the_same_time_keep_their_own_report(tmp_path, reports):
    def save(i):
        report = Report(tmp_path / "sample_a.mp4")
        report.add(f"run {i}")
        return report.save()

    with ThreadPoolExecutor(20) as pool:
        shown = list(pool.map(save, range(100)))
    assert len(set(shown)) == 100
    assert {p.read_text("utf-8").strip() for p in reports.iterdir()} == {f"run {i}" for i in range(100)}
