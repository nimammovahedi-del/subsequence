"""Subset Inter and JetBrains Mono (both SIL Open Font License 1.1) to Latin and write WOFF2 files
for the static site. Run once when the font set changes; the output is
committed under subsequence/site/assets/fonts/.

    pip install fonttools brotli      # build-time only, not a runtime dependency
    python scripts/make_fonts.py [/usr/share/fonts/opentype/inter] [/usr/share/fonts/truetype/jetbrains-mono]
"""
import sys
from pathlib import Path

from fontTools import subset

SRC = Path(sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/opentype/inter")
OUT = Path(__file__).resolve().parent.parent / "subsequence" / "site" / "assets" / "fonts"
FACES = ["Inter-Regular", "Inter-Medium", "InterDisplay-Light", "InterDisplay-Regular", "InterDisplay-Medium",
         "InterDisplay-SemiBold"]
UNICODES = ("U+0020-007E,U+00A0-00FF,U+0131,U+0152-0153,U+02C6,U+02DA,U+02DC,U+2010-2027,"
            "U+2030-203A,U+2044,U+20AC,U+2122,U+2190-2193,U+2212")

# The wordmark uses one more weight; only its letters are kept.
WORDMARK_FACES = ["InterDisplay-Bold"]
WORDMARK_TEXT = "Subsequence"

OUT.mkdir(parents=True, exist_ok=True)
for face in WORDMARK_FACES:
    dest = OUT / f"{face}.woff2"
    subset.main([str(SRC / f"{face}.otf"), f"--text={WORDMARK_TEXT}", "--flavor=woff2",
                 "--layout-features=kern", "--desubroutinize", f"--output-file={dest}"])
    print(f"{dest.name}: {dest.stat().st_size:,} bytes")
for face in FACES:
    dest = OUT / f"{face}.woff2"
    subset.main([str(SRC / f"{face}.otf"), f"--unicodes={UNICODES}", "--flavor=woff2",
                 "--layout-features=kern,liga,calt,tnum,case", "--desubroutinize",
                 f"--output-file={dest}"])
    print(f"{dest.name}: {dest.stat().st_size:,} bytes")

# Labels and numbers use JetBrains Mono (SIL Open Font License 1.1), ASCII and a few marks only.
MONO_SRC = Path(sys.argv[2] if len(sys.argv) > 2 else "/usr/share/fonts/truetype/jetbrains-mono")
for face in ["JetBrainsMono-Light", "JetBrainsMono-Regular", "JetBrainsMono-Medium"]:
    dest = OUT / f"{face}.woff2"
    subset.main([str(MONO_SRC / f"{face}.ttf"), "--unicodes=U+0020-007E,U+00A0,U+00B7,U+2013,U+2014,U+2019,U+2026",
                 "--flavor=woff2", "--layout-features=kern", "--desubroutinize", f"--output-file={dest}"])
    print(f"{dest.name}: {dest.stat().st_size:,} bytes")
