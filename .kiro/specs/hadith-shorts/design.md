# Design: Hadith motion films

`~/www/abuhafs-faith-shorts/hadith/`, state in `~/.cache/abuhafs-hadith/`; from the clip on it is the existing line (`factory/`).
1. `find.py`: site tables hadiths + videos.subtitle_srt -> quoted sayings of Bukhari and Muslim, narrations joined into one hadith (4,357), matched to 3,074 lessons by 3-word runs. 1,825 are read by the sheikh.
2. `screen.py`: draw / words / no, topic, score.
3. `pick.py`: for each usable hadith the best reading; the clip = his reading and the plain sentence of explanation beside it, 15 to 55 s.
4. Existing line: second hearing, cut, scenes, render, last look. The hadith text on screen is checked against the book.

The site's `grade` column says "sahih" for all 40,431 rows of seven books, Ibn Majah and Mishkat included, so it is not used. Only Bukhari and Muslim are taken.
