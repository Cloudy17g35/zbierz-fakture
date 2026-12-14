# Zbierz fakturę

Lokalna aplikacja, która pobiera Twoje **faktury zakupowe z KSeF** (Krajowy System e-Faktur, API 2.0)
i pokazuje je w liście **od najnowszych, po 10 na stronę**, z **terminem płatności** każdej faktury:
co jest po terminie, co trzeba zapłacić w ciągu 7 dni, a co później. Kafelki u góry sumują
kwoty ze wszystkich pobranych faktur.

Aplikacja działa tylko na Twoim komputerze (`http://127.0.0.1:8765`). Nie ma serwera w chmurze.

## Jak się logujesz

Używamy **tokenu KSeF**: to najprostsza bezpieczna metoda dla jednej firmy.

1. W [Aplikacji Podatnika KSeF](https://ksef.podatki.gov.pl/) zaloguj się (np. profilem zaufanym)
   i wygeneruj token z jednym uprawnieniem: **przeglądanie faktur**. Taki token nie pozwala
   wystawiać faktur ani zmieniać uprawnień.
2. W aplikacji wpisz NIP firmy i wklej token. Zaznacz „Zapamiętaj w pęku kluczy systemu”.
3. Przy następnych uruchomieniach klikasz tylko „Połącz”: token czeka w pęku kluczy
   (macOS Keychain, Menedżer poświadczeń Windows, Secret Service w Linuksie).

Co dzieje się pod spodem (zgodnie z [dokumentacją KSeF 2.0](https://github.com/CIRFMF/ksef-docs/blob/main/uwierzytelnianie.md)):
`POST /auth/challenge` → token i znacznik czasu szyfrowane RSA-OAEP (SHA-256) kluczem publicznym KSeF →
`POST /auth/ksef-token` → oczekiwanie na `GET /auth/{referenceNumber}` → `POST /auth/token/redeem`.
Krótki token dostępowy jest odświeżany przez `POST /auth/token/refresh`, a po jego wygaśnięciu
aplikacja loguje się ponownie zapisanym tokenem KSeF.

Token nigdy nie trafia do plików aplikacji ani do przeglądarki po zalogowaniu.

## Uruchomienie

Wymagany Python 3.11 lub nowszy.

```bash
git clone https://github.com/Cloudy17g35/zbierz-fakture.git
cd zbierz-fakture
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
zbierz-fakture                     # otworzy przeglądarkę na http://127.0.0.1:8765
```

Przykładowe dane, bez łączenia z KSeF:

```bash
zbierz-fakture --demo
```

Opcje: `--port 8765`, `--no-browser`. Na ekranie logowania możesz wybrać środowisko KSeF:
produkcyjne, przedprodukcyjne (demo) albo testowe.

## Skąd bierze się termin płatności

KSeF w liście faktur (metadanych) nie podaje terminu płatności. Aplikacja:

1. pobiera listę faktur, w których Twoja firma jest nabywcą (`POST /invoices/query/metadata`,
   `subjectType: Subject2`), przy pierwszym uruchomieniu z ostatnich 90 dni, potem tylko nowe;
2. dla każdej nowej faktury raz pobiera jej XML (`GET /invoices/ksef/{numer}`) i odczytuje
   `Platnosc/TerminPlatnosci/Termin` (przy ratach bierze najwcześniejszą), znacznik `Zaplacono`
   i numer rachunku;
3. zapisuje to w `~/.zbierz-fakture/` (bez tokenu), więc kolejne uruchomienia nie pytają KSeF
   o te same faktury.

KSeF ma limity zapytań (m.in. 64 pobrania faktury na godzinę). Jeśli faktur jest więcej,
aplikacja pokaże, że resztę terminów dociągnie przy następnym odświeżeniu.

## Testy

```bash
pip install -e '.[dev]'
pytest
```

## Zapłacone i niezapłacone

Domyślnie widzisz tylko **niezapłacone** faktury. Filtry nad listą przełączają na zapłacone albo wszystkie.

KSeF nie wie, czy zapłaciłeś przelewem. Faktura jest zapłacona, gdy:
- sprzedawca zaznaczył to na fakturze (pole `Zaplacono` albo zapłata w całości), albo
- klikniesz przy niej „Oznacz zapłatę”. To oznaczenie zapisuje się tylko lokalnie
  w `~/.zbierz-fakture/` i można je cofnąć.

## Automatyczne logowanie

Gdy przy logowaniu zaznaczysz „Zapamiętaj w pęku kluczy systemu”, kolejne uruchomienia aplikacji
logują się same NIP-em i tokenem z pęku kluczy. „Wyloguj” kończy sesję do następnego uruchomienia,
a „Usuń zapisany token z tego komputera” wyłącza automatyczne logowanie.

## Na później

- logowanie certyfikatem KSeF,
- przypomnienia o zbliżającym się terminie.
