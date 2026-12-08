# OLX Sniper

Skanuje OLX co ~10–20 minut, uczy się cen rynkowych i wysyła powiadomienie na telefon, gdy pojawi się oferta tańsza od rynku albo ktoś obniży cenę poniżej progu.

Wersja dla iPhone'a działa za darmo w chmurze GitHuba (GitHub Actions). Telefon nie musi nic robić w tle: dostaje tylko powiadomienia z ntfy, a panel otwierasz w Safari.

## Instalacja z iPhone'a

### 1. Powiadomienia
1. Zainstaluj **ntfy** z App Store.
2. Kliknij **+** i wymyśl losowy temat, np. `olx-k3j9x0a1bz7q`. Każdy, kto zna nazwę, może czytać powiadomienia, więc nie dawaj oczywistej.

### 2. Repozytorium na GitHubie
1. Załóż darmowe konto na github.com.
2. **New repository** → nazwa `olx-sniper` → **Public** (wtedy GitHub Actions i strona z panelem są bez limitu za darmo) → Create.
3. **Add file → Upload files** → wgraj z aplikacji Pliki: `olx_sniper.py`, `config.json`, `README.md` (po rozpakowaniu zipa) → Commit.
4. **Add file → Create new file** → w nazwie wpisz dokładnie `.github/workflows/sniper.yml` → wklej zawartość pliku `sniper.yml` → Commit.

### 3. Sekrety (temat ntfy nie będzie widoczny publicznie)
**Settings → Secrets and variables → Actions → New repository secret:**
- `NTFY_TOPIC` = Twój temat z kroku 1
- `DISCORD_WEBHOOK` = URL webhooka (opcjonalnie)

### 4. Start
1. **Actions** → włącz workflowy, jeśli GitHub zapyta.
2. **OLX Sniper → Run workflow → tryb: test**. Powinno przyjść powiadomienie.
3. Od teraz skanuje sam. Pierwszy przebieg każdego wyszukiwania tylko zbiera dane, bez alertów.

### 5. Panel w Safari
**Settings → Pages → Branch: main, folder: /docs → Save.** Po paru minutach panel będzie pod adresem
`https://TWOJA-NAZWA.github.io/olx-sniper/`. W Safari: Udostępnij → „Do ekranu początkowego”.

## Skąd „realne ceny sprzedaży”

OLX nie pokazuje cen, za które coś się sprzedało. Sniper zapamiętuje każdą ofertę. Jeśli ogłoszenie zniknie w ciągu 14 dni od pojawienia się, liczy je jako **prawdopodobnie sprzedane**. Mediana z takich ofert to szacowana cena sprzedaży. Dopóki nie ma min. 5 „sprzedanych”, punktem odniesienia jest mediana aktywnych ofert. Sensowne dane będą po 2–3 dniach.

## Wyszukiwania — `config.json`

Edytujesz w aplikacji GitHub albo na github.com (ikona ołówka). Zmiany działają od następnego skanu. Jeden model = jedno wyszukiwanie, wtedy mediana jest dokładna.

| Pole | Co robi |
|---|---|
| `name` | Nazwa w powiadomieniu |
| `query` | Fraza wyszukiwania na OLX |
| `must_contain` | Tytuł musi zawierać wszystkie te słowa |
| `exclude_words` | Odrzuca tytuły z tymi fragmentami (np. „uszkodz” łapie „uszkodzona”) |
| `min_price` / `max_price` | Odcina śmieci i źle wpisane ceny |
| `alert_below_pct` | 0.8 = alarm, gdy cena ≤ 80% rynku |

## Gdy coś nie działa

- **Actions → ostatni przebieg → Skan OLX** pokazuje log. Jeśli widać błędy 403 od OLX, znaczy że OLX blokuje serwery GitHuba. Wtedy trzeba uruchamiać skaner z komputera (`start.bat`) albo z Androida (Termux, `instaluj.sh`).
- GitHub potrafi opóźniać zaplanowane uruchomienia o kilkanaście minut, zwłaszcza w godzinach szczytu.

## Inne sposoby uruchomienia

- Komputer z Windows: `start.bat`, panel z formularzem na http://localhost:8080
- Android: Termux + `bash instaluj.sh`, komenda `sniper`
