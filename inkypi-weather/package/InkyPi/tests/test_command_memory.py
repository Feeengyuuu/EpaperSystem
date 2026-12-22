from runtime.command_memory import CommandPeakMeter


def _set_hwm(proc, hwm_kb, rss_kb=50_000):
    (proc / "status").write_text(f"Name:\tpython\nVmHWM:\t{hwm_kb} kB\nVmRSS:\t{rss_kb} kB\n", encoding="ascii")


def _proc(tmp_path, hwm_kb):
    proc = tmp_path / "proc-self"
    proc.mkdir(exist_ok=True)
    _set_hwm(proc, hwm_kb)
    (proc / "clear_refs").write_text("", encoding="ascii")
    return proc


def test_start_folds_the_peak_into_the_lifetime_peak_and_resets_it(tmp_path):
    proc = _proc(tmp_path, hwm_kb=240 * 1024)
    meter = CommandPeakMeter(proc)

    meter.start()
    # The kernel now reports the peak since the reset.
    _set_hwm(proc, 130 * 1024)

    assert (proc / "clear_refs").read_text(encoding="ascii") == "5"
    assert meter.command_peak_mb() == 130
    assert meter.lifetime_peak_mb() == 240


def test_lifetime_peak_follows_a_command_that_exceeds_it(tmp_path):
    proc = _proc(tmp_path, hwm_kb=100 * 1024)
    meter = CommandPeakMeter(proc)
    meter.start()
    _set_hwm(proc, 180 * 1024)

    assert meter.command_peak_mb() == 180
    assert meter.lifetime_peak_mb() == 180


def test_no_command_peak_before_the_first_command(tmp_path):
    meter = CommandPeakMeter(_proc(tmp_path, hwm_kb=90 * 1024))

    assert meter.command_peak_mb() is None
    assert meter.lifetime_peak_mb() == 90


def test_unsupported_platform_reports_nothing(tmp_path):
    meter = CommandPeakMeter(tmp_path / "missing")

    meter.start()

    assert meter.command_peak_mb() is None
    assert meter.lifetime_peak_mb() is None


def test_reset_failure_disables_command_peaks_but_keeps_the_lifetime_peak(tmp_path):
    proc = _proc(tmp_path, hwm_kb=150 * 1024)
    (proc / "clear_refs").unlink()
    (proc / "clear_refs").mkdir()
    meter = CommandPeakMeter(proc)

    meter.start()
    meter.start()

    assert meter.command_peak_mb() is None
    assert meter.lifetime_peak_mb() == 150


def test_detail_splits_rss_and_measures_the_commands_own_writes(tmp_path):
    from runtime.command_memory import memory_and_write_fields

    proc = _proc(tmp_path, hwm_kb=100 * 1024)
    megabyte = 1024 * 1024
    (proc / "io").write_text(f"rchar: 9\nwrite_bytes: {5 * megabyte}\ncancelled_write_bytes: 7\n", encoding="ascii")
    with (proc / "status").open("a", encoding="ascii") as handle:
        handle.write(f"RssAnon:\t{40 * 1024} kB\nRssFile:\t{20 * 1024} kB\nVmSwap:\t{8 * 1024} kB\n")
    meter = CommandPeakMeter(proc)
    meter.start()
    (proc / "io").write_text(f"rchar: 9\nwrite_bytes: {8 * megabyte}\n", encoding="ascii")

    assert memory_and_write_fields(meter) == (
        "rss_anon_mb: 40.0 | rss_file_mb: 20.0 | process_swap_mb: 8.0 | "
        "command_write_mb: 3.0 | process_write_mb: 8.0"
    )


def test_detail_reports_none_without_proc_files(tmp_path):
    from runtime.command_memory import memory_and_write_fields

    expected = (
        "rss_anon_mb: None | rss_file_mb: None | process_swap_mb: None | "
        "command_write_mb: None | process_write_mb: None"
    )
    assert memory_and_write_fields(CommandPeakMeter(tmp_path / "missing")) == expected
    assert memory_and_write_fields(object()) == expected
