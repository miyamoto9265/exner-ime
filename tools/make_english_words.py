"""日本語入力中に英単語を見分けるための単語表 assets/english_words.txt を作る。

使い方: python tools/make_english_words.py <SCOWL を展開したフォルダ>
  SCOWL 2020.12.07(http://wordlist.aspell.net/、作者 Kevin Atkinson、使用・再配布・改変・販売を許す許諾)の
  final/english-words.* と american-words.* の 20 番まで(よく使う語、約 1 万語)の 4 文字以上の語に、IT の語を足す。
  35 番まで(約 4 万語)にすると、日本語の 1 字の打ち間違いが英字になる数が約 2 倍になった(yous・nits など)。

ローマ字としてそのまま読める語(made・same・sushi など)は入れない。日本語として打った可能性があり、
英字にすると日本語が化けるので(english.py は、ローマ字で読めない所を含む語だけを英字にする)。
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner.english import readable  # noqa: E402

LEVELS = (10, 20)
# SCOWL の語は 4 文字以上だけ。3 文字以下の語(mas・but・day・job・get)は、日本語の打ち間違い
# (masu の u 抜け、なかった の打ち間違い)が英字になりやすい。短い語は IT_WORDS に書いたものだけ

# SCOWL に無いか、20 番より後にある IT・ネットの語と、よく打つ短い語(小文字で打つことの多いもの)。
# 3 文字以下の語はこの表のものだけ
IT_WORDS = """
git github gitlab npm pnpm npx yarn pip pypi conda venv python java javascript typescript js ts json yaml yml toml
html css scss sql api apis url urls http https ssh cli gui ui ux ide vscode vim emacs docker kubernetes kubectl
aws gcp azure linux ubuntu debian macos windows ios android iphone ipad mac pc cpu gpu gpus ram ssd hdd usb wifi
bluetooth pdf csv tsv zip exe dll app apps repo repos commit commits push pull merge rebase branch fork clone diff
patch pr prs deploy debug bug bugs fix fixes test tests issue issues slack discord zoom google youtube twitter
excel powerpoint notion figma chatgpt claude openai gemini llm llms gpt ml cuda pytorch tensorflow numpy pandas
react vue nextjs nodejs deno rust golang swift kotlin ruby rails php laravel django flask fastapi redis mysql
postgres postgresql sqlite mongodb nginx apache cloudflare vercel netlify heroku firebase supabase oauth jwt
token tokens logout signin signup email gmail outlook wiki readme todo ok ci cd db vm os qa id ip dns ssl
tls vpn lan cdn sdk sdks env dev devs prod staging localhost backend frontend fullstack config configs refactor
lint linter prettier eslint webpack vite npm runtime middleware endpoint endpoints schema schemas async await
callback callbacks param params args kwargs regex stdout stderr bash zsh shell sudo chmod grep curl wget cron
ime mozc tsf ibus utf unicode ascii emoji emojis png jpg jpeg gif svg webp mp3 mp4 wav obs twitch tiktok
instagram facebook amazon netflix spotify apple microsoft nvidia intel amd dropbox onedrive icloud
log logs key keys bug fix tags app web dev pull push
startup startups backup backups login logins timeout timeouts lunch release releases cache cached rebase issue
repo repos
""".split()


def main(scowl):
    words = set()
    final = os.path.join(scowl, "final")
    for level in LEVELS:
        for name in (f"english-words.{level}", f"american-words.{level}"):
            with open(os.path.join(final, name), encoding="latin-1") as f:
                words.update(w for w in f.read().split() if re.fullmatch("[a-z]{4,}", w))
    words.update(w for w in IT_WORDS if re.fullmatch("[a-z]{2,}", w))
    kept = sorted(w for w in words if not readable(w))
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "english_words.txt")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("# 日本語入力中に英字のまま残す英単語(tools/make_english_words.py が作る)。\n")
        f.write("# SCOWL 2020.12.07 (Copyright 2000-2018 by Kevin Atkinson) の 20 番までと IT の語。許諾は THIRD_PARTY_NOTICES.txt\n")
        f.write("\n".join(kept) + "\n")
    print(f"{len(words)} 語のうち、ローマ字で読めない {len(kept)} 語を {out} に書いた")


if __name__ == "__main__":
    main(sys.argv[1])
