#!/usr/bin/env python3
"""
Watch2Night — static SEO pages generator (pilot: Poland, US, UK).

Builds plain HTML pages that search engines can read, from the same data the
app uses, by calling the PUBLIC Watch2Night backend (no API keys needed here):

  /pl/                       hub: all services for Poland
  /pl/<service>/top-10/      official Top 10 (movies + series) of a service
  /pl/<service>/nowosci/     titles newly added to a service
  /us/..., /gb/...           same in English (".../new/")
  /us/free-movies-tonight/   free, legal services (Tubi, Pluto TV...) — also /gb/
  /trending-vs-popular/      short evergreen explainer (English)
  /us/top-10-streaming-this-week/   No. 1–3 of every service side by side
                             (/gb/ the same, /pl/top-10-tygodnia/ in Polish)
Top 10 pages show each title's movement since last week (NEW, ↑2, ↓1) and how
many weeks in a row it has been in the chart (kept in top10_history.json).
  /sitemap.xml, /robots.txt

Run from the root of the website repo:   python tools/seo/generate.py
Runs weekly via .github/workflows/seo-pages.yml.

Safe by design: a page whose data can't be loaded keeps its previous version;
if the backend is unreachable the script exits with an error and writes
nothing (the workflow then simply commits nothing).
Uses only the Python standard library.
"""
import datetime
import html
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BACKEND = os.environ.get("W2N_BACKEND", "https://watchtogether-backend-zxwy.onrender.com").rstrip("/")
SITE = "https://watch2night.com"
PLAY_URL = "https://play.google.com/store/apps/details?id=com.watch2night.app"
ROOT = pathlib.Path(os.environ.get("W2N_SITE_ROOT", pathlib.Path(__file__).resolve().parents[2]))
CACHE_FILE = ROOT / "tools" / "seo" / "overview_cache.json"
HISTORY_FILE = ROOT / "tools" / "seo" / "top10_history.json"   # last week's Top 10s, for "what changed"

MAX_SERVICES_PER_COUNTRY = 10    # top of the backend's list for that country
NEW_ITEMS = 12                   # per type (movies / series) on "new" pages
REQUEST_GAP_SECONDS = float(os.environ.get("W2N_GAP", "2.3"))  # backend allows 30 requests/min per IP — stay under it
MAX_TRANSLATIONS_PER_RUN = 300   # Polish descriptions fetched per run (cached afterwards)
OVERVIEW_MAX_CHARS = 260

# Other names people search for a service (shown in the page text).
ALIASES = {
    "en": {"prime": "Amazon Prime Video or Amazon Prime", "hbo": "HBO Max or HBO", "disney": "Disney Plus",
           "apple": "Apple TV+ or Apple TV Plus", "paramount": "Paramount Plus", "itvx": "ITV Hub or ITV X",
           "all4": "Channel 4 or All 4", "channel5": "Channel 5 or My5", "iplayer": "BBC iPlayer"},
}
# Services that always get pages in a country, even if they're not in the
# backend's main list (people search for them).
PRIORITY_SERVICES = {"GB": ["itvx", "all4", "channel5"]}
# Free, legal, ad-supported services for the "free tonight" page.
FREE_SERVICES = {"US": ["tubi", "plutotv", "plex"], "GB": ["itvx", "all4", "channel5", "plutotv"],
                 "CA": ["tubi", "plutotv", "cbcgem"], "DE": ["ard", "zdf", "arte", "plutotv", "joyn"],
                 "FR": ["francetv", "arte", "tfoneplus", "m6plus", "plutotv"]}
FREE_SLUG = "free-movies-tonight"
FREE_ITEMS = 8   # per service and type

# ── Countries in the pilot ─────────────────────────────────────────────────
COUNTRIES = {
    "PL": {"slug": "pl", "lang": "pl", "new_slug": "nowosci", "combo_slug": "top-10-tygodnia"},
    "US": {"slug": "us", "lang": "en", "new_slug": "new", "combo_slug": "top-10-streaming-this-week"},
    "GB": {"slug": "gb", "lang": "en", "new_slug": "new", "combo_slug": "top-10-streaming-this-week"},
    "CA": {"slug": "ca", "lang": "en", "new_slug": "new", "combo_slug": "top-10-streaming-this-week"},
    "DE": {"slug": "de", "lang": "de", "new_slug": "neu", "combo_slug": "top-10-der-woche", "free_slug": "kostenlos-heute-abend"},
    "FR": {"slug": "fr", "lang": "fr", "new_slug": "nouveautes", "combo_slug": "top-10-de-la-semaine", "free_slug": "films-gratuits-ce-soir"},
}
COUNTRY_IN = {  # "in <country>" as used in sentences
    "pl": {"PL": "w Polsce"},
    "en": {"US": "in the US", "GB": "in the UK", "CA": "in Canada"},
    "de": {"DE": "in Deutschland"},
    "fr": {"FR": "en France"},
}
COUNTRY_NAME = {
    "PL": {"pl": "Polska", "en": "Poland", "de": "Polen", "fr": "Pologne"},
    "US": {"pl": "USA", "en": "United States", "de": "USA", "fr": "États-Unis"},
    "GB": {"pl": "Wielka Brytania", "en": "United Kingdom", "de": "Großbritannien", "fr": "Royaume-Uni"},
    "CA": {"pl": "Kanada", "en": "Canada", "de": "Kanada", "fr": "Canada"},
    "DE": {"pl": "Niemcy", "en": "Germany", "de": "Deutschland", "fr": "Allemagne"},
    "FR": {"pl": "Francja", "en": "France", "de": "Frankreich", "fr": "France"},
}

MONTHS_PL = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia",
             "września", "października", "listopada", "grudnia"]
MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]
MONTHS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
             "septembre", "octobre", "novembre", "décembre"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]

TXT = {
    "pl": {
        "top_title": "Top 10 {svc} {cin} – filmy i seriale tego tygodnia | Watch2Night",
        "top_h1": "Top 10 {svc} {cin}",
        "top_desc": "Oficjalne Top 10 filmów i seriali na {svc} {cin}, aktualizacja z {date}. Sprawdź, co teraz ogląda cały kraj, i wybierz coś na dziś wieczór.",
        "top_intro": "Oficjalne zestawienie Top 10 publikowane przez {svc} {cin}. Lista z {date} — aktualizujemy ją co tydzień.",
        "new_title": "Nowości na {svc} {cin} – co nowego w tym tygodniu | Watch2Night",
        "new_h1": "Nowości na {svc} {cin}",
        "new_desc": "Filmy i seriale, które właśnie pojawiły się na {svc} {cin} (stan na {date}). Zobacz, co nowego do obejrzenia.",
        "new_intro": "Tytuły, które niedawno trafiły do katalogu {svc} {cin}. Stan na {date} — aktualizujemy co tydzień.",
        "movies": "Filmy", "series": "Seriale",
        "cta_top": "Przeglądaj Top 10 {svc} w Watch2Night",
        "cta_new": "Znajdź coś na dziś w Watch2Night",
        "cta_note": "Watch2Night: przesuwasz propozycje i w minutę wiesz, co obejrzeć.",
        "other_services": "Inne serwisy {cin}",
        "other_countries": "Inne kraje",
        "top_link": "Top 10", "new_link": "Nowości",
        "hub_title": "Co obejrzeć dziś wieczorem? Top 10 i nowości {cin} | Watch2Night",
        "hub_h1": "Co obejrzeć dziś wieczorem {cin}?",
        "hub_desc": "Oficjalne Top 10 i nowości w serwisach streamingowych {cin}: Netflix, Prime Video, Disney+, HBO Max i inne. Aktualizacja co tydzień.",
        "hub_intro": "Wybierz serwis, żeby zobaczyć jego oficjalne Top 10 albo to, co właśnie pojawiło się w katalogu. Stan na {date}.",
        "updated": "Aktualizacja: {date}",
        "rating": "Ocena",
        "home": "Strona główna", "legal": "Informacje prawne i prywatność",
        "series_years": "serial",
        "hdr_cta": "Otwórz Watch2Night",
        "sticky_text": "Nie wiesz, co wybrać?",
        "sticky_btn": "Przesuwaj propozycje →",
        "about_title": "Czym jest Watch2Night?",
        "about_steps": ["Wybierasz swoje serwisy streamingowe i nastrój.",
                        "Przesuwasz propozycje: zostawiasz te, które Ci się podobają.",
                        "W minutę masz listę na dziś wieczór — za darmo, bez rejestracji."],
        "about_btn": "Wypróbuj teraz",
        "play": "Pobierz aplikację na Androida",
        "top_h2_movie": "Top 10 filmów na {svc} w tym tygodniu",
        "top_h2_tv_series": "Top 10 seriali na {svc} w tym tygodniu",
        "mv_new": "NOWOŚĆ", "mv_same": "bez zmian",
        "mv_up": "w górę o {n}", "mv_down": "w dół o {n}",
        "mv_weeks": "{n}. tydzień w Top 10",
        "combo_title": "Top 10 tygodnia we wszystkich serwisach {cin} – Netflix, Prime Video i inne | Watch2Night",
        "combo_h1": "Co jest na szczycie w każdym serwisie {cin}?",
        "combo_desc": "Pierwsze miejsca oficjalnych Top 10 wszystkich serwisów {cin} w jednym miejscu: {svcs}. Aktualizacja z {date}.",
        "combo_intro": "Podium oficjalnych Top 10 każdego serwisu streamingowego {cin}, obok siebie. Stan na {date}, aktualizacja co tydzień.",
        "combo_movies": "Filmy na podium w tym tygodniu",
        "combo_series": "Seriale na podium w tym tygodniu",
        "combo_multi": "W Top 10 więcej niż jednego serwisu",
        "combo_multi_note": "W tym tygodniu w Top 10 na: {svcs}.",
        "combo_full": "Pełne Top 10",
        "combo_link": "Top 10 wszystkich serwisów",
    },
    "en": {
        "top_title": "{svc} Top 10 this week {cin} – today's top movies & shows | Watch2Night",
        "top_h1": "{svc} Top 10 this week {cin}",
        "top_desc": "What's in the {svc} Top 10 right now {cin}: the official most-watched movies and shows, updated {date}. See today's chart and pick something for tonight.",
        "top_intro": "The official Top 10 chart published by {svc} {cin} — what everyone is watching right now. List from {date}; we refresh it every week.",
        "new_title": "New on {svc} this week {cin} – new movies & series | Watch2Night",
        "new_h1": "New on {svc} this week {cin}",
        "new_desc": "Every new movie and series on {svc} this week {cin} (as of {date}). See what's new to watch tonight.",
        "new_intro": "Titles that just arrived in the {svc} catalog {cin} this week. As of {date} — refreshed every week.",
        "alias": "Also known as {alias}.",
        "free_title": "Free movies to watch tonight {cin}, legally | Watch2Night",
        "free_h1": "Free movies & shows to watch tonight {cin}",
        "free_desc": "Watch tonight for free and legally {cin}: popular movies and shows on {svcs}. No subscription needed. Updated {date}.",
        "free_intro": "Everything below is free and legal to stream {cin}: these services show ads instead of charging a subscription. Most popular titles as of {date}, refreshed every week.",
        "free_note": "Free with ads on {svc} — no subscription.",
        "free_link": "Free tonight",
        "cta_free": "Swipe through free picks in Watch2Night",
        "movies": "Movies", "series": "Shows",
        "cta_top": "Swipe through the {svc} Top 10 in Watch2Night",
        "cta_new": "Find something for tonight in Watch2Night",
        "cta_note": "Watch2Night: swipe through picks and know what to watch in a minute.",
        "other_services": "Other services {cin}",
        "other_countries": "Other countries",
        "top_link": "Top 10", "new_link": "New",
        "hub_title": "What to watch tonight? Top 10 and new releases {cin} | Watch2Night",
        "hub_h1": "What to watch tonight {cin}?",
        "hub_desc": "Official Top 10 charts and new arrivals on streaming services {cin}: Netflix, Prime Video, Disney+, HBO Max and more. Updated weekly.",
        "hub_intro": "Pick a service to see its official Top 10 or what just arrived in its catalog. As of {date}.",
        "updated": "Updated: {date}",
        "rating": "Rating",
        "home": "Home", "legal": "Legal & Privacy",
        "series_years": "series",
        "hdr_cta": "Open Watch2Night",
        "sticky_text": "Not sure what to pick?",
        "sticky_btn": "Swipe through picks →",
        "about_title": "What is Watch2Night?",
        "about_steps": ["Pick your streaming services and a mood.",
                        "Swipe through suggestions and keep the ones you like.",
                        "Get tonight's shortlist in a minute — free, no sign-up."],
        "about_btn": "Try it now",
        "play": "Get the Android app",
        "top_h2_movie": "Top 10 movies on {svc} this week",
        "top_h2_tv_series": "Top 10 shows on {svc} this week",
        "mv_new": "NEW", "mv_same": "no change",
        "mv_up": "up {n}", "mv_down": "down {n}",
        "mv_weeks": "week {n} in the Top 10",
        "combo_title": "Top 10 streaming this week {cin} – Netflix, Prime Video, Apple TV & more | Watch2Night",
        "combo_h1": "What's top on every streaming service this week {cin}?",
        "combo_desc": "The No. 1 to 3 of every official streaming Top 10 {cin} side by side: {svcs}. Updated {date}.",
        "combo_intro": "The top three of each streaming service's official Top 10 {cin}, side by side. As of {date}, refreshed every week.",
        "combo_movies": "Top movies on each service this week",
        "combo_series": "Top shows on each service this week",
        "combo_multi": "In more than one service's Top 10",
        "combo_multi_note": "In this week's Top 10 on {svcs}.",
        "combo_full": "Full Top 10",
        "combo_link": "All services' Top 10",
    },
    "de": {
        "top_title": "{svc} Top 10 der Woche {cin} – Filme & Serien heute | Watch2Night",
        "top_h1": "{svc} Top 10 der Woche {cin}",
        "top_desc": "Die offiziellen Top 10 Filme und Serien bei {svc} {cin}, Stand {date}. Sieh nach, was gerade alle schauen, und finde etwas für heute Abend.",
        "top_intro": "Die offiziellen Top 10, veröffentlicht von {svc} {cin} – das, was gerade alle schauen. Liste vom {date}; wir aktualisieren sie jede Woche.",
        "new_title": "Neu bei {svc} diese Woche {cin} – neue Filme & Serien | Watch2Night",
        "new_h1": "Neu bei {svc} diese Woche {cin}",
        "new_desc": "Alle neuen Filme und Serien bei {svc} diese Woche {cin} (Stand {date}). Was gibt es heute Abend Neues zu sehen?",
        "new_intro": "Titel, die diese Woche neu im Katalog von {svc} {cin} sind. Stand {date} — jede Woche aktualisiert.",
        "movies": "Filme", "series": "Serien",
        "cta_top": "Die {svc} Top 10 in Watch2Night durchswipen",
        "cta_new": "Etwas für heute Abend in Watch2Night finden",
        "cta_note": "Watch2Night: Vorschläge durchswipen und in einer Minute wissen, was du schaust.",
        "other_services": "Weitere Dienste {cin}",
        "other_countries": "Andere Länder",
        "top_link": "Top 10", "new_link": "Neu",
        "hub_title": "Was heute Abend schauen? Top 10 und Neuheiten {cin} | Watch2Night",
        "hub_h1": "Was heute Abend schauen {cin}?",
        "hub_desc": "Offizielle Top 10 und Neuheiten der Streamingdienste {cin}: Netflix, Prime Video, Disney+, RTL+ und mehr. Jede Woche aktualisiert.",
        "hub_intro": "Wähle einen Dienst, um seine offiziellen Top 10 oder die neuesten Titel im Katalog zu sehen. Stand {date}.",
        "updated": "Aktualisiert: {date}",
        "rating": "Bewertung",
        "home": "Startseite", "legal": "Rechtliches & Datenschutz",
        "series_years": "Serie",
        "hdr_cta": "Watch2Night öffnen",
        "sticky_text": "Keine Idee, was du schauen sollst?",
        "sticky_btn": "Vorschläge swipen →",
        "about_title": "Was ist Watch2Night?",
        "about_steps": ["Wähle deine Streamingdienste und eine Stimmung.",
                        "Swipe durch die Vorschläge und behalte, was dir gefällt.",
                        "In einer Minute steht deine Liste für heute Abend — kostenlos, ohne Anmeldung."],
        "about_btn": "Jetzt ausprobieren",
        "play": "Android-App holen",
        "alias": "Auch bekannt als {alias}.",
        "free_title": "Kostenlos streamen heute Abend {cin} – legal | Watch2Night",
        "free_h1": "Kostenlose Filme & Serien für heute Abend {cin}",
        "free_desc": "Heute Abend kostenlos und legal streamen {cin}: beliebte Filme und Serien bei {svcs}. Ohne Abo. Stand {date}.",
        "free_intro": "Alles hier ist {cin} kostenlos und legal: Mediatheken der Sender und werbefinanzierte Dienste, ohne Abo. Beliebteste Titel, Stand {date}, jede Woche aktualisiert.",
        "free_note": "Kostenlos bei {svc} — ohne Abo.",
        "free_link": "Kostenlos heute",
        "cta_free": "Kostenlose Vorschläge in Watch2Night swipen",
        "top_h2_movie": "Top 10 Filme bei {svc} diese Woche",
        "top_h2_tv_series": "Top 10 Serien bei {svc} diese Woche",
        "mv_new": "NEU", "mv_same": "unverändert",
        "mv_up": "{n} Plätze hoch", "mv_down": "{n} Plätze runter",
        "mv_weeks": "{n}. Woche in den Top 10",
        "combo_title": "Top 10 der Woche bei allen Streamingdiensten {cin} – Netflix, Prime Video & mehr | Watch2Night",
        "combo_h1": "Was ist diese Woche bei jedem Streamingdienst ganz oben {cin}?",
        "combo_desc": "Die Plätze 1 bis 3 der offiziellen Top 10 aller Streamingdienste {cin} nebeneinander: {svcs}. Stand {date}.",
        "combo_intro": "Die ersten drei der offiziellen Top 10 jedes Streamingdienstes {cin}, nebeneinander. Stand {date}, jede Woche aktualisiert.",
        "combo_movies": "Top-Filme bei jedem Dienst diese Woche",
        "combo_series": "Top-Serien bei jedem Dienst diese Woche",
        "combo_multi": "In den Top 10 mehrerer Dienste",
        "combo_multi_note": "Diese Woche in den Top 10 bei {svcs}.",
        "combo_full": "Alle Top 10",
        "combo_link": "Top 10 aller Dienste",
    },
    "fr": {
        "top_title": "Top 10 {svc} de la semaine {cin} – films & séries du moment | Watch2Night",
        "top_h1": "Top 10 {svc} de la semaine {cin}",
        "top_desc": "Le Top 10 officiel des films et séries sur {svc} {cin}, mis à jour le {date}. Découvrez ce que tout le monde regarde et trouvez quoi voir ce soir.",
        "top_intro": "Le classement Top 10 officiel publié par {svc} {cin} — ce que tout le monde regarde en ce moment. Liste du {date} ; mise à jour chaque semaine.",
        "new_title": "Nouveautés {svc} cette semaine {cin} – nouveaux films & séries | Watch2Night",
        "new_h1": "Nouveautés {svc} cette semaine {cin}",
        "new_desc": "Tous les nouveaux films et séries sur {svc} cette semaine {cin} (au {date}). Quoi de neuf à regarder ce soir ?",
        "new_intro": "Les titres arrivés cette semaine dans le catalogue {svc} {cin}. Au {date} — mis à jour chaque semaine.",
        "movies": "Films", "series": "Séries",
        "cta_top": "Parcourir le Top 10 {svc} dans Watch2Night",
        "cta_new": "Trouver quoi regarder ce soir avec Watch2Night",
        "cta_note": "Watch2Night : faites défiler les suggestions et sachez quoi regarder en une minute.",
        "other_services": "Autres services {cin}",
        "other_countries": "Autres pays",
        "top_link": "Top 10", "new_link": "Nouveautés",
        "hub_title": "Que regarder ce soir ? Top 10 et nouveautés {cin} | Watch2Night",
        "hub_h1": "Que regarder ce soir {cin} ?",
        "hub_desc": "Top 10 officiels et nouveautés des services de streaming {cin} : Netflix, Prime Video, Disney+, Canal+ et plus. Mis à jour chaque semaine.",
        "hub_intro": "Choisissez un service pour voir son Top 10 officiel ou ses dernières nouveautés. Au {date}.",
        "updated": "Mis à jour : {date}",
        "rating": "Note",
        "home": "Accueil", "legal": "Mentions légales & confidentialité",
        "series_years": "série",
        "hdr_cta": "Ouvrir Watch2Night",
        "sticky_text": "Vous ne savez pas quoi choisir ?",
        "sticky_btn": "Faire défiler les idées →",
        "about_title": "Qu'est-ce que Watch2Night ?",
        "about_steps": ["Choisissez vos services de streaming et une ambiance.",
                        "Faites défiler les suggestions et gardez celles qui vous plaisent.",
                        "En une minute, votre sélection pour ce soir — gratuit, sans inscription."],
        "about_btn": "Essayer maintenant",
        "play": "Télécharger l'app Android",
        "alias": "Aussi appelé {alias}.",
        "free_title": "Films gratuits à regarder ce soir {cin}, en toute légalité | Watch2Night",
        "free_h1": "Films & séries gratuits à regarder ce soir {cin}",
        "free_desc": "Regarder gratuitement et légalement ce soir {cin} : films et séries populaires sur {svcs}. Sans abonnement. Mis à jour le {date}.",
        "free_intro": "Tout ce qui suit est gratuit et légal {cin} : plateformes des chaînes et services financés par la publicité, sans abonnement. Titres les plus populaires au {date}, mis à jour chaque semaine.",
        "free_note": "Gratuit sur {svc} — sans abonnement.",
        "free_link": "Gratuit ce soir",
        "cta_free": "Parcourir les idées gratuites dans Watch2Night",
        "top_h2_movie": "Top 10 des films sur {svc} cette semaine",
        "top_h2_tv_series": "Top 10 des séries sur {svc} cette semaine",
        "mv_new": "NOUVEAU", "mv_same": "stable",
        "mv_up": "gagne {n} places", "mv_down": "perd {n} places",
        "mv_weeks": "{n}e semaine dans le Top 10",
        "combo_title": "Top 10 streaming de la semaine {cin} – Netflix, Prime Video & plus | Watch2Night",
        "combo_h1": "Qu'est-ce qui est en tête sur chaque service cette semaine {cin} ?",
        "combo_desc": "Les places 1 à 3 de chaque Top 10 officiel de streaming {cin}, côte à côte : {svcs}. Mis à jour le {date}.",
        "combo_intro": "Le podium du Top 10 officiel de chaque service de streaming {cin}, côte à côte. Au {date}, mis à jour chaque semaine.",
        "combo_movies": "Les films en tête sur chaque service cette semaine",
        "combo_series": "Les séries en tête sur chaque service cette semaine",
        "combo_multi": "Dans le Top 10 de plusieurs services",
        "combo_multi_note": "Cette semaine dans le Top 10 de {svcs}.",
        "combo_full": "Top 10 complet",
        "combo_link": "Top 10 de tous les services",
    },
}


def fmt_date(d, lang):
    if lang == "de":
        return f"{d.day}. {MONTHS_DE[d.month - 1]} {d.year}"
    if lang == "fr":
        return f"{'1er' if d.day == 1 else d.day} {MONTHS_FR[d.month - 1]} {d.year}"
    if lang == "pl":
        return f"{d.day} {MONTHS_PL[d.month - 1]} {d.year}"
    return f"{MONTHS_EN[d.month - 1]} {d.day}, {d.year}"


# ── Backend access (polite, with retries for Render's cold start) ──────────
_last_call = [0.0]


def get_json(path, params=None, attempts=5):
    url = f"{BACKEND}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(1, attempts + 1):
        wait = REQUEST_GAP_SECONDS - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Watch2Night-SEO-generator/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < attempts:
                time.sleep(10 * attempt)
                continue
            print(f"  ! {e.code} for {url}", file=sys.stderr)
            return None
        except Exception as e:  # timeouts, connection resets (cold start)
            if attempt < attempts:
                time.sleep(10 * attempt)
                continue
            print(f"  ! {type(e).__name__} for {url}: {e}", file=sys.stderr)
            return None
    return None


# ── Polish descriptions (MOTN only has en/es/fr/de; backend translates) ────
def load_cache():
    try:
        return json.loads(CACHE_FILE.read_text("utf-8"))
    except Exception:
        return {}


def save_cache(cache):
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True, indent=0), "utf-8")


_translations_done = [0]


def localized_overview(item, lang, cache):
    if lang in ("en", "es", "fr", "de"):
        return item.get("overview") or ""
    imdb = item.get("watchmode_id")
    if not imdb:
        return ""
    bucket = cache.setdefault(lang, {})
    if imdb in bucket:
        return bucket[imdb]
    if _translations_done[0] >= MAX_TRANSLATIONS_PER_RUN:
        return ""
    _translations_done[0] += 1
    data = get_json(f"/api/title/{urllib.parse.quote(imdb)}", {"language": lang})
    text = (data or {}).get("overview") or ""
    if text:
        bucket[imdb] = text
    return text


# ── HTML ───────────────────────────────────────────────────────────────────
CSS = """
:root{--bg:#080a10;--surface:#151a28;--ink:#f4f1e8;--muted:#8a90a6;--amber:#ffb020;--teal:#34d9c0;--border:#282f47}
*{box-sizing:border-box;margin:0;padding:0}
body{background:linear-gradient(180deg,#05060a 0%,#0a1024 55%,#16265a 100%) fixed;color:var(--ink);font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.5;padding:2rem 1rem 4rem}
.page{max-width:760px;margin:0 auto}
a{color:var(--teal)}
.top{display:flex;justify-content:space-between;align-items:center;gap:1rem;margin-bottom:1.6rem;font-size:.85rem}
.brand{font-weight:800;letter-spacing:.12em;text-transform:uppercase;color:var(--amber);text-decoration:none}
h1{font-size:clamp(1.7rem,5vw,2.4rem);line-height:1.1;margin-bottom:.6rem}
h2{font-size:1.25rem;margin:2rem 0 .8rem;color:var(--teal)}
h3{font-size:1.05rem;margin:1.2rem 0 .6rem;color:var(--ink)}
.mv{display:inline-block;font-size:.72rem;font-weight:800;letter-spacing:.04em;border-radius:999px;padding:.08rem .5rem;margin-left:.4rem;vertical-align:middle;white-space:nowrap}
.mv.new{background:var(--amber);color:#1a1305}
.mv.up{background:rgba(52,217,192,.15);color:var(--teal)}
.mv.down{background:rgba(255,120,120,.12);color:#ff9b9b}
.mv.same{background:#232a40;color:var(--muted)}
.weeks{color:var(--amber);font-size:.8rem;margin:.1rem 0 .2rem}
.combo{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:.7rem}
.combo .box{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:.8rem .9rem}
.combo .box strong{display:block;margin-bottom:.4rem}
.combo ol{margin:0 0 .5rem 1.2rem;font-size:.9rem}
.combo li{margin-bottom:.25rem}
.combo a{font-size:.85rem}
.intro{color:#cfd3e0;margin-bottom:1.2rem}
.insight{color:#d7dae5;background:rgba(52,217,192,.07);border-left:3px solid var(--teal);padding:.6rem .8rem;border-radius:0 10px 10px 0;margin:-.2rem 0 .9rem;font-size:.92rem}
.updated{color:var(--muted);font-size:.8rem;margin-bottom:1.2rem}
.cta{display:inline-block;background:var(--amber);color:#1a1305;font-weight:800;text-decoration:none;padding:.85rem 1.2rem;border-radius:999px;margin:.4rem 0 .3rem}
.cta-note{color:var(--muted);font-size:.85rem;margin-bottom:1rem}
ol.titles,ul.titles{list-style:none}
.titles li{display:flex;gap:.9rem;background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:.75rem;margin-bottom:.7rem}
.rank{font-weight:900;font-size:1.6rem;color:var(--amber);min-width:2.1rem;text-align:center;align-self:center}
.titles img{width:84px;height:126px;object-fit:cover;border-radius:8px;flex:none;background:#0c101a}
.meta{color:var(--muted);font-size:.82rem;margin:.15rem 0 .35rem}
.t-name{font-weight:700;font-size:1.02rem}
.ov{font-size:.88rem;color:#d7dae5}
.links{display:flex;flex-wrap:wrap;gap:.45rem;margin-top:.5rem}
.links a{background:var(--surface);border:1px solid var(--border);border-radius:999px;padding:.35rem .8rem;text-decoration:none;font-size:.85rem}
.svc{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:.9rem 1rem;margin-bottom:.7rem;display:flex;justify-content:space-between;align-items:center;gap:1rem;flex-wrap:wrap}
.svc strong{font-size:1.05rem}
footer{margin-top:2.5rem;color:var(--muted);font-size:.8rem;text-align:center}
body{padding-bottom:calc(110px + var(--ad-bottom,0px))}
.hdr-cta{background:var(--amber);color:#1a1305;font-weight:800;text-decoration:none;padding:.45rem .9rem;border-radius:999px;white-space:nowrap}
.about{background:linear-gradient(135deg,#1c2338,#151a28);border:1px solid #3a4466;border-radius:16px;padding:1.1rem 1.2rem;margin:1.6rem 0}
.about h2{margin:0 0 .6rem;color:var(--amber)}
.about ol{margin:0 0 .9rem 1.2rem;color:#d7dae5}
.about li{margin-bottom:.3rem}
.about .row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center}
.about .cta{margin:0}
.play{color:var(--teal);font-weight:700}
.stickybar{position:fixed;left:0;right:0;bottom:calc(var(--ad-bottom,0px) + env(safe-area-inset-bottom,0px));z-index:50;
  background:rgba(12,16,26,.96);border-top:1px solid #3a4466;backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);
  display:flex;justify-content:center;align-items:center;gap:.8rem;padding:.65rem 1rem;transition:bottom .2s}
.stickybar span{font-weight:600;font-size:.92rem}
.stickybar a{background:var(--amber);color:#1a1305;font-weight:800;text-decoration:none;padding:.6rem 1rem;border-radius:999px;white-space:nowrap;font-size:.92rem}
@media (max-width:420px){.stickybar span{display:none}.stickybar a{flex:1;text-align:center}}
@media (max-width:420px){.titles img{width:64px;height:96px}.rank{font-size:1.3rem;min-width:1.6rem}}
"""

ADSENSE = '<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-2115703553093825" crossorigin="anonymous"></script>'


def e(s):
    return html.escape(str(s or ""), quote=True)


def page_html(lang, title, desc, canonical, body, jsonld=None, app_link="/"):
    ld = f'<script type="application/ld+json">{json.dumps(jsonld, ensure_ascii=False)}</script>' if jsonld else ""
    t = TXT[lang]
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<link rel="canonical" href="{e(canonical)}">
<meta property="og:type" content="website">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{e(canonical)}">
<link rel="icon" type="image/png" href="/icons/favicon-64.png">
<style>{CSS}</style>
{ld}
{ADSENSE}
</head>
<body>
<div class="page">
<div class="top"><a class="brand" href="/">Watch2Night</a><a class="hdr-cta" href="{e(app_link)}">{e(t['hdr_cta'])}</a></div>
{body}
<footer><a href="/">Watch2Night</a> · <a href="/legal.html?lang={lang}">{e(t['legal'])}</a> · Streaming data: Movie of the Night</footer>
</div>
<div class="stickybar"><span>{e(t['sticky_text'])}</span><a href="{e(app_link)}">{e(t['sticky_btn'])}</a></div>
<script>
/* Keeps the sticky bar ABOVE Google's bottom "anchor" ad when one is shown,
   and back at the very bottom when there is none (or it was closed). */
(function(){{
  var raf=0;
  function upd(){{
    raf=0; var h=0;
    document.querySelectorAll('ins.adsbygoogle').forEach(function(el){{
      var st=el.getAttribute('data-anchor-status');
      if(st===null && el.getAttribute('data-anchor-shown')===null) return;
      if(st==='dismissed') return;
      var cs=getComputedStyle(el); if(cs.position!=='fixed'||cs.display==='none'||cs.visibility==='hidden') return;
      var r=el.getBoundingClientRect();
      if(r.height>0 && r.bottom>=window.innerHeight-2 && r.top>window.innerHeight/2) h=Math.max(h, window.innerHeight-r.top);
    }});
    document.documentElement.style.setProperty('--ad-bottom', Math.round(h)+'px');
  }}
  function later(){{ if(!raf) raf=requestAnimationFrame(upd); }}
  new MutationObserver(later).observe(document.documentElement,{{subtree:true,childList:true,attributes:true,attributeFilter:['style','data-anchor-status','data-anchor-shown']}});
  window.addEventListener('resize',later); setInterval(upd,2000); upd();
}})();
</script>
</body>
</html>
"""


GENRES_PL = {
    "Action": "Akcja", "Adventure": "Przygodowy", "Animation": "Animacja", "Comedy": "Komedia",
    "Crime": "Kryminał", "Documentary": "Dokumentalny", "Drama": "Dramat", "Family": "Familijny",
    "Fantasy": "Fantasy", "History": "Historyczny", "Horror": "Horror", "Music": "Muzyczny",
    "Mystery": "Tajemnica", "Romance": "Romans", "Science Fiction": "Sci-Fi", "Thriller": "Thriller",
    "War": "Wojenny", "Western": "Western", "Reality": "Reality show", "News": "Wiadomości",
    "Talk Show": "Talk-show", "Sport": "Sport", "Biography": "Biograficzny", "Musical": "Musical",
}


GENRES_DE = {
    "Action": "Action", "Adventure": "Abenteuer", "Animation": "Animation", "Comedy": "Komödie",
    "Crime": "Krimi", "Documentary": "Dokumentation", "Drama": "Drama", "Family": "Familie",
    "Fantasy": "Fantasy", "History": "Historie", "Horror": "Horror", "Music": "Musik",
    "Mystery": "Mystery", "Romance": "Liebesfilm", "Science Fiction": "Science-Fiction", "Thriller": "Thriller",
    "War": "Krieg", "Western": "Western", "Reality": "Reality-TV", "Biography": "Biografie",
}
GENRES_FR = {
    "Action": "Action", "Adventure": "Aventure", "Animation": "Animation", "Comedy": "Comédie",
    "Crime": "Policier", "Documentary": "Documentaire", "Drama": "Drame", "Family": "Familial",
    "Fantasy": "Fantastique", "History": "Histoire", "Horror": "Horreur", "Music": "Musique",
    "Mystery": "Mystère", "Romance": "Romance", "Science Fiction": "Science-fiction", "Thriller": "Thriller",
    "War": "Guerre", "Western": "Western", "Reality": "Téléréalité", "Biography": "Biographie",
}


def g_name(g, lang):
    return {"pl": GENRES_PL, "de": GENRES_DE, "fr": GENRES_FR}.get(lang, {}).get(g, g)


INS = {
    "pl": {
        "top_new": "Na 1. miejscu: {t}{y} — nowość na szczycie w tym tygodniu.",
        "top_stay": "Na 1. miejscu: {t}{y} — {n}. tydzień z rzędu na szczycie.",
        "top_first": "Na 1. miejscu: {t}{y}.",
        "changed": "{n} z {total} pozycji to nowe wejścia w porównaniu z poprzednim tygodniem.",
        "changed_none": "Lista bez zmian w składzie w porównaniu z poprzednim tygodniem.",
        "genre": "Najczęstszy gatunek: {g} ({n} z {total}).",
        "span": "Najnowsza premiera to {t} ({y}), najstarszy tytuł na liście — {t2} ({y2}).",
        "new_count": "W zestawieniu {n} {word}{genre}.",
        "new_words": ("tytuł", "tytuły", "tytułów"),
        "new_genre": ", najczęściej z gatunku {g}",
        "new_recent": " {k} z nich to premiery z {y} roku lub nowsze.",
    },
    "de": {
        "top_new": "Auf Platz 1: {t}{y} — neu an der Spitze diese Woche.",
        "top_stay": "Auf Platz 1: {t}{y} — {n}. Woche in Folge an der Spitze.",
        "top_first": "Auf Platz 1: {t}{y}.",
        "changed": "{n} der {total} Einträge sind neu im Vergleich zur Vorwoche.",
        "changed_none": "Dieselben Titel wie letzte Woche, nur die Reihenfolge hat sich geändert.",
        "genre": "Häufigstes Genre: {g} ({n} von {total}).",
        "span": "Die neueste Veröffentlichung ist {t} ({y}), der älteste Titel auf der Liste {t2} ({y2}).",
        "new_count": "Diese Liste hat {n} {word}{genre}.",
        "new_words": ("Titel", "Titel", "Titel"),
        "new_genre": ", am häufigsten {g}",
        "new_recent": " {k} davon erschienen {y} oder später.",
    },
    "fr": {
        "top_new": "En tête : {t}{y} — nouveau numéro 1 cette semaine.",
        "top_stay": "En tête : {t}{y} — {n}e semaine consécutive à la première place.",
        "top_first": "En tête : {t}{y}.",
        "changed": "{n} des {total} titres sont nouveaux par rapport à la semaine dernière.",
        "changed_none": "Les mêmes titres que la semaine dernière, seul l'ordre a changé.",
        "genre": "Genre le plus fréquent : {g} ({n} sur {total}).",
        "span": "La sortie la plus récente est {t} ({y}) ; le titre le plus ancien de la liste est {t2} ({y2}).",
        "new_count": "Cette liste compte {n} {word}{genre}.",
        "new_words": ("titre", "titres", "titres"),
        "new_genre": ", le plus souvent {g}",
        "new_recent": " {k} d'entre eux sont sortis en {y} ou après.",
    },
    "en": {
        "top_new": "At No. 1: {t}{y} — new at the top this week.",
        "top_stay": "At No. 1: {t}{y} — week {n} in a row at the top.",
        "top_first": "At No. 1: {t}{y}.",
        "changed": "{n} of the {total} entries are new compared with last week.",
        "changed_none": "Same titles as last week, only the order changed.",
        "genre": "Most common genre: {g} ({n} of {total}).",
        "span": "The newest release is {t} ({y}); the oldest title on the list is {t2} ({y2}).",
        "new_count": "This list has {n} {word}{genre}.",
        "new_words": ("title", "titles", "titles"),
        "new_genre": ", most often {g}",
        "new_recent": " {k} of them were released in {y} or later.",
    },
}


def pl_plural(n, forms):
    one, few, many = forms
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def top_genre(items, lang):
    counts = {}
    for it in items:
        for g in (it.get("genres") or [])[:2]:
            counts[g] = counts.get(g, 0) + 1
    if not counts:
        return None, 0
    g, n = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    return g_name(g, lang), n


def load_history():
    try:
        return json.loads(HISTORY_FILE.read_text("utf-8"))
    except Exception:
        return {}


def _strip_ref(entry):
    return {k: v for k, v in (entry or {}).items() if k != "ref"}


def top10_analyse(key, items, lang, history, today):
    """Compares this week's list with LAST week's and returns
    (insight sentences, {id: (badge class, badge text, weeks in a row)}).

    history[key] = this week's list + "ref" = last week's list. A re-run in the
    same week (under 5 days after the stored list) keeps comparing with last
    week instead of with itself."""
    t = INS[lang]
    tt = TXT[lang]
    if not items:
        return "", {}
    ids = [it.get("watchmode_id") for it in items]
    cur = history.get(key)
    ref = None
    anchor = today            # the date this week's list was first stored
    if cur and cur.get("ids"):
        days = (today - datetime.date.fromisoformat(cur["date"])).days
        if days < 5 and "ref" in cur:      # re-run in the same week
            ref = cur.get("ref")
            anchor = datetime.date.fromisoformat(cur["date"])
        else:                              # a new week (or history from before movement badges)
            ref = _strip_ref(cur)
    top = items[0]
    ytxt = f" ({top['year']})" if top.get("year") else ""
    sentences, moves, streak = [], {}, {}
    if ref and ref.get("ids"):
        ref_ids = ref["ids"]
        ref_streak = ref.get("streak") or {}
        for i, wid in enumerate(ids, start=1):
            if wid in ref_ids:
                before = ref_ids.index(wid) + 1
                streak[wid] = ref_streak.get(wid, 1) + 1
                if before > i:
                    moves[wid] = ("up", tt["mv_up"].format(n=before - i), f"↑{before - i}")
                elif before < i:
                    moves[wid] = ("down", tt["mv_down"].format(n=i - before), f"↓{i - before}")
                else:
                    moves[wid] = ("same", tt["mv_same"], "=")
            else:
                streak[wid] = 1
                moves[wid] = ("new", tt["mv_new"], tt["mv_new"])
        if ref.get("top") == ids[0]:
            weeks = ref.get("weeks", 1) + 1
            sentences.append(t["top_stay"].format(t=top.get("title"), y=ytxt, n=weeks))
        else:
            weeks = 1
            sentences.append(t["top_new"].format(t=top.get("title"), y=ytxt))
        fresh = len([i for i in ids if i not in set(ref_ids)])
        sentences.append(t["changed"].format(n=fresh, total=len(ids)) if fresh else t["changed_none"])
    else:
        weeks = 1
        streak = {wid: 1 for wid in ids}
        sentences.append(t["top_first"].format(t=top.get("title"), y=ytxt))
    history[key] = {"date": anchor.isoformat(), "ids": ids, "top": ids[0], "weeks": weeks,
                    "streak": streak, "ref": _strip_ref(ref) if ref else None}
    g, n = top_genre(items, lang)
    if g and n >= 2:
        sentences.append(t["genre"].format(g=g, n=n, total=len(items)))
    dated = [it for it in items if it.get("year")]
    if len(dated) >= 2:
        newest = max(dated, key=lambda x: x["year"]); oldest = min(dated, key=lambda x: x["year"])
        if newest["year"] != oldest["year"]:
            sentences.append(t["span"].format(t=newest.get("title"), y=newest["year"], t2=oldest.get("title"), y2=oldest["year"]))
    out = {}
    for wid in ids:
        cls, txt, short = moves.get(wid, (None, None, None))
        out[wid] = (cls, txt, streak.get(wid, 1), short)
    return " ".join(sentences), out


def new_insight(items, lang, today):
    t = INS[lang]
    if not items:
        return ""
    n = len(items)
    word = pl_plural(n, t["new_words"]) if lang == "pl" else (t["new_words"][0] if n == 1 else t["new_words"][1])
    g, gn = top_genre(items, lang)
    text = t["new_count"].format(n=n, word=word, genre=t["new_genre"].format(g=g) if g and gn >= 2 else "")
    year = today.year - 1
    k = len([it for it in items if (it.get("year") or 0) >= year])
    if k:
        text += t["new_recent"].format(k=k, y=year)
    return text


def title_li(item, lang, cache, rank=None, move=None):
    t = TXT[lang]
    year = item.get("year") or ""
    if item.get("end_year") and item.get("end_year") != year:
        year = f"{year}–{item['end_year']}"
    genres = ", ".join(g_name(g, lang) for g in (item.get("genres") or [])[:3])
    bits = [str(year)] if year else []
    if genres:
        bits.append(genres)
    if item.get("rating"):
        bits.append(f"★ {item['rating']}")
    ov = localized_overview(item, lang, cache).strip()
    if len(ov) > OVERVIEW_MAX_CHARS:
        ov = ov[:OVERVIEW_MAX_CHARS].rsplit(" ", 1)[0] + "…"
    img = f'<img src="{e(item["poster_url"])}" alt="{e(item.get("title"))}" loading="lazy" width="84" height="126">' if item.get("poster_url") else ""
    rank_html = f'<div class="rank">{rank}</div>' if rank else ""
    badge, weeks_html = "", ""
    if move:
        cls, txt, weeks, short = move
        if cls:
            badge = f'<span class="mv {cls}" title="{e(txt)}" aria-label="{e(txt)}">{e(short)}</span>'
        if weeks and weeks >= 2:
            weeks_html = f'<div class="weeks">{e(t["mv_weeks"].format(n=weeks))}</div>'
    return (f'<li>{rank_html}{img}<div><div class="t-name">{e(item.get("title"))}{badge}</div>'
            f'{weeks_html}<div class="meta">{e(" · ".join(bits))}</div>'
            f'{f"<p class=ov>{e(ov)}</p>" if ov else ""}</div></li>')


def about_box(lang, app_link):
    t = TXT[lang]
    steps = "".join(f"<li>{e(x)}</li>" for x in t["about_steps"])
    return (f'<section class="about"><h2>{e(t["about_title"])}</h2><ol>{steps}</ol>'
            f'<div class="row"><a class="cta" href="{e(app_link)}">{e(t["about_btn"])}</a>'
            f'<a class="play" href="{PLAY_URL}" rel="noopener">{e(t["play"])}</a></div></section>')


def item_list_ld(name, items, is_series):
    return {
        "@context": "https://schema.org", "@type": "ItemList", "name": name,
        "itemListElement": [
            {"@type": "ListItem", "position": i, "item": {
                "@type": "TVSeries" if is_series else "Movie", "name": it.get("title"),
                **({"image": it["poster_url"]} if it.get("poster_url") else {}),
                **({"datePublished": str(it["year"])} if it.get("year") else {}),
            }} for i, it in enumerate(items, start=1)
        ],
    }


def alias_text(sid, lang):
    a = ALIASES.get(lang, {}).get(sid)
    return (" " + e(TXT[lang]["alias"].format(alias=a))) if a else ""


def write(path_parts, content):
    path = ROOT.joinpath(*path_parts, "index.html")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, "utf-8")
    return "/" + "/".join(path_parts) + "/"


def nav_links(region, services, lang, current_id=None):
    t = TXT[lang]
    c = COUNTRIES[region]
    cin = COUNTRY_IN[lang][region]
    svc_links = "".join(
        f'<a href="/{c["slug"]}/{s["id"]}/{"top-10" if s.get("has_top10") else c["new_slug"]}/">{e(s["label"])}</a>'
        for s in services if s["id"] != current_id)
    other = "".join(
        f'<a href="/{COUNTRIES[r]["slug"]}/">{e(COUNTRY_NAME[r][lang])}</a>' for r in COUNTRIES if r != region)
    svc_links += f'<a href="/{c["slug"]}/{c["combo_slug"]}/">{e(t["combo_link"])}</a>'
    if region in FREE_SERVICES and "free_link" in t:
        svc_links += f'<a href="/{c["slug"]}/{c.get("free_slug", FREE_SLUG)}/">{e(t["free_link"])}</a>'
    return (f'<h2>{e(t["other_services"].format(cin=cin))}</h2><div class="links">{svc_links}</div>'
            f'<h2>{e(t["other_countries"])}</h2><div class="links">{other}</div>')


def build_country(region, today, cache, history):
    c = COUNTRIES[region]
    lang = c["lang"]
    t = TXT[lang]
    cin = COUNTRY_IN[lang][region]
    date = fmt_date(today, lang)
    print(f"== {region}")
    plats = get_json("/api/platforms", {"region": region})
    if not plats or not plats.get("platforms"):
        print(f"  ! no platform list for {region} — skipping country", file=sys.stderr)
        return []
    services = [{"id": p["id"], "label": p.get("label") or p["id"], "has_top10": bool(p.get("has_top10"))}
                for p in plats["platforms"]][:MAX_SERVICES_PER_COUNTRY]
    everything = {p["id"]: p for p in (plats.get("platforms") or []) + (plats.get("more_platforms") or [])}
    for sid in PRIORITY_SERVICES.get(region, []):
        if sid in everything and sid not in {x["id"] for x in services}:
            p = everything[sid]
            services.append({"id": sid, "label": p.get("label") or sid, "has_top10": bool(p.get("has_top10"))})
    written = []
    top_lists = []   # (service, {"movie": [...], "tv_series": [...]}) for the combined page

    for s in services:
        svc = s["label"]
        # Official Top 10 (movies + series)
        if s["has_top10"]:
            lists = {}
            for ctype in ("movie", "tv_series"):
                d = get_json("/api/top-shows", {"service": s["id"], "region": region, "content_type": ctype, "language": lang})
                lists[ctype] = sorted((d or {}).get("results") or [], key=lambda x: x.get("rank") or 99)
            if lists["movie"] or lists["tv_series"]:
                top_lists.append((s, lists))
                h1 = t["top_h1"].format(svc=svc, cin=cin)
                body = [f"<h1>{e(h1)}</h1>",
                        f'<p class="intro">{e(t["top_intro"].format(svc=svc, cin=cin, date=date))}{alias_text(s["id"], lang)}</p>',
                        f'<a class="cta" href="/?top10={e(s["id"])}&amp;type=movie">{e(t["cta_top"].format(svc=svc))}</a>',
                        f'<p class="cta-note">{e(t["cta_note"])}</p>']
                ld = []
                app_link = f'/?top10={s["id"]}&type=movie'
                first = True
                for ctype, label in (("movie", t["movies"]), ("tv_series", t["series"])):
                    items = lists[ctype]
                    if not items:
                        continue
                    body.append(f"<h2>{e(t['top_h2_' + ctype].format(svc=svc))}</h2>")
                    ins, moves = top10_analyse(f"{region}/{s['id']}/{ctype}", items, lang, history, today)
                    if ins:
                        body.append(f'<p class="insight">{e(ins)}</p>')
                    body.append('<ol class="titles">')
                    body += [title_li(it, lang, cache, rank=it.get("rank") or i, move=moves.get(it.get("watchmode_id")))
                             for i, it in enumerate(items, start=1)]
                    body.append("</ol>")
                    if first:
                        body.append(about_box(lang, app_link))
                        first = False
                    ld.append(item_list_ld(f"{h1} – {label}", items, ctype == "tv_series"))
                body.append(nav_links(region, services, lang, current_id=s["id"]))
                url = f'{SITE}/{c["slug"]}/{s["id"]}/top-10/'
                written.append(write([c["slug"], s["id"], "top-10"], page_html(
                    lang, t["top_title"].format(svc=svc, cin=cin), t["top_desc"].format(svc=svc, cin=cin, date=date),
                    url, "\n".join(body), ld, app_link=app_link)))
                print(f"  ✓ {written[-1]}")
            else:
                print(f"  - {region}/{s['id']} top 10 empty — kept previous page if any")

        # New on the service
        lists = {}
        for ctype in ("movie", "tv_series"):
            d = get_json("/api/recently-added", {"platforms": s["id"], "region": region, "limit": NEW_ITEMS,
                                                 "page": 1, "content_type": ctype, "language": lang})
            items = (d or {}).get("results") or []
            lists[ctype] = sorted(items, key=lambda x: (-(x.get("year") or 0), x.get("title") or ""))
        if lists["movie"] or lists["tv_series"]:
            h1 = t["new_h1"].format(svc=svc, cin=cin)
            body = [f"<h1>{e(h1)}</h1>",
                    f'<p class="intro">{e(t["new_intro"].format(svc=svc, cin=cin, date=date))}{alias_text(s["id"], lang)}</p>',
                    f'<a class="cta" href="/?platform={e(s["id"])}&amp;type=movie">{e(t["cta_new"])}</a>',
                    f'<p class="cta-note">{e(t["cta_note"])}</p>']
            ld = []
            app_link = f'/?platform={s["id"]}&type=movie'
            first = True
            for ctype, label in (("movie", t["movies"]), ("tv_series", t["series"])):
                items = lists[ctype]
                if not items:
                    continue
                body.append(f"<h2>{e(label)}</h2>")
                ins = new_insight(items, lang, today)
                if ins:
                    body.append(f'<p class="insight">{e(ins)}</p>')
                body.append('<ul class="titles">')
                body += [title_li(it, lang, cache) for it in items]
                body.append("</ul>")
                if first:
                    body.append(about_box(lang, app_link))
                    first = False
                ld.append(item_list_ld(f"{h1} – {label}", items, ctype == "tv_series"))
            if s["has_top10"]:
                body.append(f'<div class="links"><a href="/{c["slug"]}/{s["id"]}/top-10/">{e(t["top_link"])} {e(svc)}</a></div>')
            body.append(nav_links(region, services, lang, current_id=s["id"]))
            url = f'{SITE}/{c["slug"]}/{s["id"]}/{c["new_slug"]}/'
            written.append(write([c["slug"], s["id"], c["new_slug"]], page_html(
                lang, t["new_title"].format(svc=svc, cin=cin), t["new_desc"].format(svc=svc, cin=cin, date=date),
                url, "\n".join(body), ld, app_link=app_link)))
            print(f"  ✓ {written[-1]}")
        else:
            print(f"  - {region}/{s['id']} new: nothing — kept previous page if any")

    # All services' Top 10 side by side
    written += build_combined(region, today, top_lists, services)

    # Free, legal services tonight
    free_written = build_free(region, today, cache, plats, services)
    written += free_written

    # Hub page for the country (links to whatever pages exist on disk)
    rows = []
    if (ROOT / c["slug"] / c["combo_slug"] / "index.html").exists():
        rows.append(f'<div class="svc"><strong>{e(t["combo_h1"].format(cin=cin))}</strong><div class="links">'
                    f'<a href="/{c["slug"]}/{c["combo_slug"]}/">{e(t["combo_link"])}</a></div></div>')
    if (ROOT / c["slug"] / c.get("free_slug", FREE_SLUG) / "index.html").exists() and "free_link" in t:
        rows.append(f'<div class="svc"><strong>{e(t["free_h1"].format(cin=cin))}</strong><div class="links">'
                    f'<a href="/{c["slug"]}/{c.get("free_slug", FREE_SLUG)}/">{e(t["free_link"])}</a></div></div>')
    for s in services:
        links = []
        if (ROOT / c["slug"] / s["id"] / "top-10" / "index.html").exists():
            links.append(f'<a href="/{c["slug"]}/{s["id"]}/top-10/">{e(t["top_link"])}</a>')
        if (ROOT / c["slug"] / s["id"] / c["new_slug"] / "index.html").exists():
            links.append(f'<a href="/{c["slug"]}/{s["id"]}/{c["new_slug"]}/">{e(t["new_link"])}</a>')
        if links:
            rows.append(f'<div class="svc"><strong>{e(s["label"])}</strong><div class="links">{"".join(links)}</div></div>')
    if rows:
        other = "".join(f'<a href="/{COUNTRIES[r]["slug"]}/">{e(COUNTRY_NAME[r][lang])}</a>' for r in COUNTRIES if r != region)
        body = (f'<h1>{e(t["hub_h1"].format(cin=cin))}</h1>'
                f'<p class="intro">{e(t["hub_intro"].format(date=date))}</p>'
                f'<a class="cta" href="/">{e(t["cta_new"])}</a><p class="cta-note">{e(t["cta_note"])}</p>'
                + "".join(rows)
                + about_box(lang, "/")
                + f'<h2>{e(t["other_countries"])}</h2><div class="links">{other}</div>')
        written.append(write([c["slug"]], page_html(
            lang, t["hub_title"].format(cin=cin), t["hub_desc"].format(cin=cin), f'{SITE}/{c["slug"]}/', body)))
        print(f"  ✓ {written[-1]}")
    return written


def build_combined(region, today, top_lists, services):
    """No. 1–3 of every service's official Top 10 side by side, plus titles
    that are in more than one service's chart this week."""
    if len(top_lists) < 2:
        return []
    c = COUNTRIES[region]
    lang = c["lang"]
    t = TXT[lang]
    cin = COUNTRY_IN[lang][region]
    date = fmt_date(today, lang)
    names = ", ".join(s["label"] for s, _ in top_lists)
    body = [f'<h1>{e(t["combo_h1"].format(cin=cin))}</h1>',
            f'<p class="intro">{e(t["combo_intro"].format(cin=cin, date=date))}</p>',
            f'<a class="cta" href="/">{e(t["cta_new"])}</a><p class="cta-note">{e(t["cta_note"])}</p>']
    ld = []
    first = True
    for ctype, head in (("tv_series", t["combo_series"]), ("movie", t["combo_movies"])):
        boxes = []
        for s, lists in top_lists:
            items = lists.get(ctype) or []
            if not items:
                continue
            lis = "".join(f'<li>{e(it.get("title"))}{f" ({it["year"]})" if it.get("year") else ""}</li>' for it in items[:3])
            boxes.append(f'<div class="box"><strong>{e(s["label"])}</strong><ol>{lis}</ol>'
                         f'<a href="/{c["slug"]}/{s["id"]}/top-10/">{e(t["combo_full"])} {e(s["label"])} →</a></div>')
        if boxes:
            body.append(f"<h2>{e(head)}</h2>")
            body.append(f'<div class="combo">{"".join(boxes)}</div>')
            if first:
                body.append(about_box(lang, "/"))
                first = False
    # titles in several services' charts
    seen = {}
    for s, lists in top_lists:
        for ctype in ("movie", "tv_series"):
            for it in lists.get(ctype) or []:
                wid = it.get("watchmode_id")
                if not wid:
                    continue
                entry = seen.setdefault(wid, {"item": it, "svcs": []})
                if s["label"] not in entry["svcs"]:
                    entry["svcs"].append(s["label"])
    multi = [v for v in seen.values() if len(v["svcs"]) >= 2]
    multi.sort(key=lambda v: (-len(v["svcs"]), v["item"].get("title") or ""))
    if multi:
        body.append(f'<h2>{e(t["combo_multi"])}</h2><ul class="titles">')
        for v in multi[:10]:
            it = v["item"]
            img = f'<img src="{e(it["poster_url"])}" alt="{e(it.get("title"))}" loading="lazy" width="84" height="126">' if it.get("poster_url") else ""
            body.append(f'<li>{img}<div><div class="t-name">{e(it.get("title"))}</div>'
                        f'<p class="ov">{e(t["combo_multi_note"].format(svcs=", ".join(v["svcs"])))}</p></div></li>')
        body.append("</ul>")
    body.append(nav_links(region, services, lang))
    url = f'{SITE}/{c["slug"]}/{c["combo_slug"]}/'
    path = write([c["slug"], c["combo_slug"]], page_html(
        lang, t["combo_title"].format(cin=cin), t["combo_desc"].format(cin=cin, svcs=names, date=date),
        url, "\n".join(body), None, app_link="/"))
    print(f"  ✓ {path}")
    return [path]


def build_free(region, today, cache, plats, services):
    """Popular titles on free, ad-supported services (legal alternatives)."""
    if region not in FREE_SERVICES:
        return []
    c = COUNTRIES[region]
    lang = c["lang"]
    t = TXT[lang]
    if "free_title" not in t:
        return []
    cin = COUNTRY_IN[lang][region]
    date = fmt_date(today, lang)
    known = {p["id"]: (p.get("label") or p["id"]) for p in (plats.get("platforms") or []) + (plats.get("more_platforms") or [])}
    free = [(sid, known[sid]) for sid in FREE_SERVICES[region] if sid in known]
    if not free:
        print(f"  - {region} free: none of {FREE_SERVICES[region]} offered — skipped")
        return []
    sections, ld = [], []
    for sid, label in free:
        block = []
        for ctype, tlabel in (("movie", t["movies"]), ("tv_series", t["series"])):
            d = get_json("/api/discover", {"platforms": sid, "region": region, "limit": FREE_ITEMS, "page": 1,
                                           "content_type": ctype, "order_by": "popularity_1year", "language": lang})
            items = ((d or {}).get("results") or [])[:FREE_ITEMS]
            if not items:
                continue
            block.append(f"<h3>{e(tlabel)}</h3><ul class=\"titles\">")
            block += [title_li(it, lang, cache) for it in items]
            block.append("</ul>")
            ld.append(item_list_ld(f"{label} – {tlabel}", items, ctype == "tv_series"))
        if block:
            sections.append(f'<h2>{e(label)}</h2><p class="insight">{e(t["free_note"].format(svc=label))}</p>'
                            + "".join(block)
                            + f'<div class="links"><a href="/?platform={e(sid)}&amp;type=movie">{e(t["cta_free"])}</a></div>')
    if not sections:
        print(f"  - {region} free: no titles — kept previous page if any")
        return []
    names = ", ".join(lbl for _, lbl in free)
    first_sid = free[0][0]
    app_link = f"/?platform={first_sid}&type=movie"
    body = [f'<h1>{e(t["free_h1"].format(cin=cin))}</h1>',
            f'<p class="intro">{e(t["free_intro"].format(cin=cin, date=date))}</p>',
            f'<a class="cta" href="{e(app_link)}">{e(t["cta_free"])}</a><p class="cta-note">{e(t["cta_note"])}</p>',
            sections[0], about_box(lang, app_link)] + sections[1:]
    body.append(nav_links(region, services, lang))
    url = f'{SITE}/{c["slug"]}/{c.get("free_slug", FREE_SLUG)}/'
    path = write([c["slug"], c.get("free_slug", FREE_SLUG)], page_html(
        lang, t["free_title"].format(cin=cin), t["free_desc"].format(cin=cin, svcs=names, date=date),
        url, "\n".join(body), ld, app_link=app_link))
    print(f"  ✓ {path}")
    return [path]


TRENDING_SLUG = "trending-vs-popular"


def write_trending_page():
    """Evergreen English explainer — people search 'trending vs popular'."""
    t = TXT["en"]
    body = """<h1>Trending vs popular: what's the difference?</h1>
<p class="intro">On streaming services and in apps like Watch2Night, "trending" and "popular" sound alike but answer different questions.</p>
<h2>Trending</h2>
<p class="ov">Trending means momentum: titles that are getting a lot more attention right now than they usually do. A new season, a surprise hit or a film everyone is talking about this week will trend, even if few people watched it last month. Trending lists change quickly, often daily.</p>
<h2>Popular</h2>
<p class="ov">Popular means overall size: titles that many people watch or look up over a longer period. A long-running series or a classic film can stay popular for years without ever trending. Popular lists change slowly.</p>
<h2>Top 10 charts</h2>
<p class="ov">A service's official Top 10 is a third thing: its own ranking of what was watched most in a country over a set period, usually a week or a day. It mixes both: new hits that are trending and big titles that are simply popular.</p>
<h2>Which one should you use?</h2>
<ul class="ov" style="margin-left:1.2rem">
<li>Want what everyone is talking about this week? Look at trending or a Top 10.</li>
<li>Want something safe that many people liked? Pick from popular titles.</li>
<li>Can't decide between them? Swipe through both in Watch2Night and keep what looks good.</li>
</ul>
<div class="links"><a href="/us/">Top 10 charts in the US</a><a href="/gb/">Top 10 charts in the UK</a><a href="/pl/">Top 10 w Polsce</a></div>
""" + about_box("en", "/")
    url = f"{SITE}/{TRENDING_SLUG}/"
    path = write([TRENDING_SLUG], page_html(
        "en", "Trending vs popular: what's the difference? | Watch2Night",
        "Trending vs popular on streaming services explained: trending is what's rising right now, popular is what many people watch over time, and Top 10 charts mix both.",
        url, body, None, app_link="/"))
    print(f"  ✓ {path}")
    return path


def write_sitemap(today):
    urls = [("/", "daily"), ("/about.html", "monthly"), ("/legal.html", "monthly")]
    if (ROOT / TRENDING_SLUG / "index.html").exists():
        urls.append((f"/{TRENDING_SLUG}/", "monthly"))
    for region, c in COUNTRIES.items():
        base = ROOT / c["slug"]
        if not base.exists():
            continue
        for index in sorted(base.rglob("index.html")):
            rel = "/" + index.parent.relative_to(ROOT).as_posix() + "/"
            urls.append((rel, "weekly"))
    lastmod = today.isoformat()
    body = "\n".join(
        f"  <url><loc>{SITE}{u}</loc><lastmod>{lastmod}</lastmod><changefreq>{f}</changefreq></url>" for u, f in urls)
    (ROOT / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{body}\n</urlset>\n', "utf-8")
    robots = ROOT / "robots.txt"
    if not robots.exists():
        robots.write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n", "utf-8")
    print(f"sitemap.xml: {len(urls)} URLs")


def main():
    today = datetime.date.today()
    print(f"Backend: {BACKEND}   Site root: {ROOT}")
    if not get_json("/"):
        print("Backend not reachable — nothing written.", file=sys.stderr)
        sys.exit(1)
    cache = load_cache()
    history = load_history()
    written = []
    for region in COUNTRIES:
        written += build_country(region, today, cache, history)
    save_cache(cache)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, sort_keys=True, indent=0), "utf-8")
    if not written:
        print("No pages could be built — nothing else written.", file=sys.stderr)
        sys.exit(1)
    written.append(write_trending_page())
    write_sitemap(today)
    print(f"Done: {len(written)} pages, {_translations_done[0]} new translations.")


if __name__ == "__main__":
    main()
