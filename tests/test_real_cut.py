"""Real ffmpeg: cut a clip from a generated video through the production cut_clip."""
import pytest

from conftest import SRT, make_video, probe
from src.shorts_cutter import cut_clip, srt_window


def test_real_cut_is_vertical_mp4_of_clip_length(tmp_path):
    lecture = make_video(tmp_path / "lecture.mp4", 10)
    srt = tmp_path / "clip.srt"
    srt.write_text(srt_window(SRT, 2.0, 6.5), encoding="utf-8")
    out = cut_clip(lecture, tmp_path / "lecture_short_01.mp4", 2.0, 6.5, aspect="9:16",
                   burn_subtitles=True, srt_path=srt, subtitle_font_size=48)
    p = probe(out)
    print("\nffprobe:", p["line"])
    assert p["codec_name"] == "h264" and "mp4" in p["format_name"]
    assert (p["width"], p["height"]) == ("1080", "1920")
    assert float(p["duration"]) == pytest.approx(4.5, abs=0.15)
    assert list(tmp_path.glob("clip.clip_*.srt")), "caption crop was not built (no burn-in)"


def test_real_cut_with_intro_offset_gets_the_same_captions(tmp_path):
    """Cutting the re-upload (3 s intro in front) with shifted times = same clip captions."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = make_video(tmp_path / "a" / "lecture.mp4", 10)
    intro = make_video(tmp_path / "b" / "lecture.mp4", 13)
    crops = []
    for video, off in ((plain, 0.0), (intro, 3.0)):
        srt = video.parent / "clip.srt"
        srt.write_text(srt_window(SRT, 2.0, 6.5, shift=off), encoding="utf-8")
        out = cut_clip(video, video.parent / "s.mp4", 2.0 + off, 6.5 + off,
                       burn_subtitles=True, srt_path=srt, subtitle_font_size=48)
        assert float(probe(out)["duration"]) == pytest.approx(4.5, abs=0.15)
        crops.append(next(video.parent.glob("clip.clip_*.srt")).read_text(encoding="utf-8"))
    assert crops[0] == crops[1] and "00:00:00,000 --> 00:00:01,000" in crops[0]
