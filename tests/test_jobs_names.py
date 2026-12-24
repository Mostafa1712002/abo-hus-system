"""Names made by the background jobs are not trusted: neither on tar's command line nor in what comes back from the server."""
import importlib, io, shutil, subprocess, sys, tarfile
from pathlib import Path
import pytest
JOBS = Path(__file__).resolve().parent.parent / 'deploy/jobs'

def test_apply_sends_only_plain_files_with_plain_names(tmp_path, monkeypatch):
    for f in ('lessons.py', 'odd.py', 'splice_loops.py'): shutil.copy(JOBS / 'lessons' / f, tmp_path)
    (tmp_path / 'vocab.json').write_text('[]'); heard = tmp_path / 'heard'; heard.mkdir()
    for n in ('1040', '-gfFBJmOTXY', '--checkpoint-action=exec=touch owned', 'a\nb'): (heard / f'{n}.srt').write_text('x')
    (tmp_path / 'secret').write_text('secret'); (heard / '77.srt').symlink_to(tmp_path / 'secret')
    monkeypatch.setenv('LESSONS_DIR', str(tmp_path)); monkeypatch.syspath_prepend(str(tmp_path)); monkeypatch.chdir(tmp_path)
    lessons = importlib.import_module('lessons'); real, sent = subprocess.run, []
    def run(cmd, **k):
        if cmd[0] == 'tar': return real(cmd, **k)
        if cmd[0] == 'ssh' and 'tar xzf' in cmd[2]: sent.append(k['input'])
        return subprocess.CompletedProcess(cmd, 0, '', '')
    monkeypatch.setattr(lessons, 'sp', type('S', (), {'run': staticmethod(run)})); monkeypatch.setattr(lessons, 'films', lambda: '')
    lessons.apply()
    assert sorted(tarfile.open(fileobj=io.BytesIO(sent[0])).getnames()) == ['./-gfFBJmOTXY.srt', './1040.srt']
    assert not (tmp_path / 'owned').exists()

def archive(*members):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode='w') as t:
        for name, link in members:
            m = tarfile.TarInfo(name)
            if link: m.type, m.linkname = tarfile.SYMTYPE, link; t.addfile(m)
            else: m.size = 2; t.addfile(m, io.BytesIO(b'{}'))
    return b.getvalue()

@pytest.mark.parametrize('bad', [('hadith/clips/../../../.bashrc', None), ('/etc/passwd', None), ('lessons/heard/--x y.srt', None), ('lessons/heard/1.srt\n', None), ('lessons/heard/5.srt', '/etc/passwd'), ('hadith/clips/h1', '/tmp')])
def test_unpack_refuses_links_and_unknown_names(tmp_path, monkeypatch, bad):
    monkeypatch.syspath_prepend(str(JOBS)); u = importlib.import_module('fetch_unpack')
    with pytest.raises(SystemExit, match='refused'): u.unpack(io.BytesIO(archive(('lessons/heard/1.srt', None), bad)), tmp_path / 'new')

def test_unpack_reads_both_archives_and_places_only_whole_clips(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(JOBS)); u = importlib.import_module('fetch_unpack')
    whole = [(f'hadith/clips/-a_1/{f}', None) for f in ('words.json', 'clip.json', 'review.json', 'voice.wav')]
    u.unpack(io.BytesIO(archive(('lessons/heard/-gfFB.srt', None)) + archive(*whole, ('hadith/clips/h2/clip.json', None))), tmp_path / 'new')
    u.place(tmp_path / 'new', tmp_path / 'H', tmp_path / 'O', tmp_path / 'C')
    assert (tmp_path / 'H/-gfFB.srt').is_file() and sorted(p.name for p in (tmp_path / 'C/-a_1').iterdir()) == ['clip.json', 'review.json', 'voice.wav', 'words.json']
    assert not (tmp_path / 'C/h2').exists()
