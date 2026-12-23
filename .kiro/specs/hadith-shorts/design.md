# Design: Hadith motion films

Code `~/www/abuhafs-faith-shorts/hadith/`, state `~/.cache/abuhafs-hadith/`; from the clip on it is the existing line (`factory/`) with `SHORTS_DIR=~/.cache/abuhafs-hadith/line`.
1. `find.py`, `find.py sunan`: quoted sayings of Bukhari and Muslim (4,357 different hadiths), then those only in the four Sunan with al-Albani's sahih or hasan (4,031), matched to 3,074 lessons by 3-word runs. Read by the sheikh: 1,825 + 827 = 2,652.
2. `screen.py`: draw 561, words only 539, not alone 1,552 (304 of them scored 3 or more get a second chance in step 4).
3. `sharh.py`: the explanation of each: Fath al-Bari, an-Nawawi on Muslim, Awn al-Mabud, Tuhfat al-Ahwadhi (full texts from OpenITI, kept in `sharh/`). Matched by words; Bukhari's numbers agree for 941 of 1,151, the rest are repeats explained elsewhere.
4. `pick.py`: hadith + explanation + up to 3 readings -> meaning, what to show, what to avoid, and one clip. Meaning goes on to the review, the scenes and the last look.
5. Words only: his words large in one of five ornament frames, no scenes.
6. `list.py`: the owner's Excel list, `/media/mostafa/Data/كتب/أبو حفص/أحاديث السلاسل.xlsx`.

Units: `abuhafs-hadith-films` (line), `abuhafs-hadith-pick`, `abuhafs-hadith-pick2`, `abuhafs-shorts-guard` + `abuhafs-shorts-here` (local render until 23:00). Start: `UNIT=abuhafs-hadith-films SHORTS_DIR=~/.cache/abuhafs-hadith/line factory/start.sh`. Never run two lines at once: they share one folder on the render box.

Gradings: the site's `grade` column says "sahih" for all 40,431 rows of seven books and is not used; al-Albani's come from `fawazahmed0/hadith-api` (`grades/`).
