from __future__ import annotations

import io
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

import gspread
import numpy as np
import pandas as pd
import requests
import streamlit as st
from google.oauth2.service_account import Credentials
from PIL import Image, ImageOps

try:
    from pyzbar.pyzbar import decode as zbar_decode

    PYZBAR_AVAILABLE = True
except Exception:
    PYZBAR_AVAILABLE = False

# ---------------------------------------------------------------------------
# Constantes & schémas Google Sheets
# ---------------------------------------------------------------------------
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

SHEET_JOURNAL = "journal"
SHEET_CONFIG = "config"
SHEET_CATALOGUE = "catalogue_unites"

JOURNAL_COLS = [
    "id",
    "date",
    "horodatage",
    "type_entree",
    "code_source",
    "nom",
    "mode_etat",
    "quantite",
    "unite",
    "kcal_par_qte",
    "prot_par_qte",
    "calories",
    "proteines",
    "notes",
]

CONFIG_COLS = ["cle", "valeur", "date_maj"]

CATALOGUE_COLS = [
    "code_source",
    "nom",
    "marque",
    "unite",
    "poids_unite_g",
    "kcal_100g",
    "prot_100g",
    "kcal_unite",
    "prot_unite",
]

DEFAULT_CONFIG = {
    "objectif_calories": 2400.0,
    "objectif_proteines": 150.0,
}

# Produits unitaires moyens pré-remplis au premier lancement (modifiables dans Sheets)
SEED_CATALOGUE = [
    ["MAN-OEUF-M", "Œuf entier (calibre M)", "Générique", "œuf", 55, 143, 12.6, 78.7, 6.9],
    ["MAN-BLANC-OEUF", "Blanc d'œuf", "Générique", "unité", 33, 52, 10.9, 17.2, 3.6],
    ["MAN-PAIN-MIE", "Pain de mie", "Générique", "tranche", 35, 265, 8.5, 92.8, 3.0],
    ["MAN-BANANE", "Banane moyenne", "Générique", "unité", 120, 90, 1.1, 108, 1.3],
    ["MAN-POMME", "Pomme moyenne", "Générique", "unité", 150, 54, 0.3, 81, 0.5],
]

# Jeu de secours si le fichier Ciqual 2025 n'est pas encore déposé dans data/
FALLBACK_CIQUAL = [
    ("DEMO-01", "Riz blanc, cru", 352.0, 7.0),
    ("DEMO-02", "Riz blanc, cuit", 130.0, 2.7),
    ("DEMO-03", "Pâtes alimentaires, crues", 355.0, 12.0),
    ("DEMO-04", "Pâtes alimentaires, cuites", 135.0, 4.7),
    ("DEMO-05", "Flocons d'avoine", 367.0, 13.0),
    ("DEMO-06", "Blanc de poulet, cru", 110.0, 23.0),
    ("DEMO-07", "Blanc de poulet, cuit", 145.0, 30.0),
    ("DEMO-08", "Lentilles vertes, sèches", 330.0, 24.5),
    ("DEMO-09", "Lentilles vertes, cuites", 116.0, 9.0),
    ("DEMO-10", "Fromage blanc 0% MG", 46.0, 8.0),
    ("DEMO-11", "Huile d'olive vierge extra", 900.0, 0.0),
    ("DEMO-12", "Lait demi-écrémé", 46.0, 3.2),
]

# Ratios usuels (poids cuit / poids sec ou cru) — ajustables dans l'interface
COOKING_PRESETS = {
    "Aucune conversion (1,00)": 1.0,
    "Pâtes / semoule (~2,60)": 2.6,
    "Riz / quinoa (~2,80)": 2.8,
    "Légumineuses sèches (~2,50)": 2.5,
    "Viande / poisson (~0,75)": 0.75,
}

COOKED_REGEX = re.compile(
    r"\b(cuit|cuite|cuits|cuites|bouilli|bouillie|vapeur|grille|grillee|"
    r"roti|rotie|poele|poelee|frit|frite|braise|braisee|mijote|mijotee)\b"
)


# ---------------------------------------------------------------------------
# Utilitaires généraux
# ---------------------------------------------------------------------------
def normalize_text(text: Any) -> str:
    if text is None:
        return ""
    s = str(text).strip().lower()
    s = "".join(
        ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", s)


def is_probably_cooked(name: str) -> bool:
    return bool(COOKED_REGEX.search(normalize_text(name)))


def guess_cooking_factor(name: str) -> float:
    n = normalize_text(name)
    if any(k in n for k in ["riz", "quinoa", "boulgour"]):
        return 2.8
    if any(k in n for k in ["pate", "spaghetti", "penne", "macaroni", "semoule", "fusilli"]):
        return 2.6
    if any(k in n for k in ["lentille", "pois chiche", "haricot sec", "feve", "pois casse"]):
        return 2.5
    if any(
        k in n
        for k in ["poulet", "dinde", "boeuf", "porc", "veau", "saumon", "cabillaud", "steak", "viande"]
    ):
        return 0.75
    return 1.0


def _clean_cell(val: Any) -> Any:
    """Convertit les types NumPy/NaN en types Python sérialisables JSON."""
    if val is None:
        return ""
    if isinstance(val, (float, np.floating)):
        if np.isnan(val) or np.isinf(val):
            return 0.0
        f = float(val)
        return int(f) if f.is_integer() else f
    if isinstance(val, (int, np.integer)):
        return int(val)
    return str(val)


def _to_sheet_float(val: Any) -> float:
    """Convertit une cellule Google Sheets (nombre brut ou texte FR/EN) en float."""
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float, np.number)):
        f = float(val)
        return 0.0 if (np.isnan(f) or np.isinf(f)) else f
    s = str(val).strip().replace("\u00a0", "").replace(" ", "")
    if not s:
        return 0.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float, np.number)) and not isinstance(val, bool):
        f = float(val)
        return None if np.isnan(f) else f
    s = str(val).strip().lower().replace("\u00a0", " ")
    if not s or s in {"-", "nd", "n/a", "traces"}:
        return None
    s = s.replace(",", ".")
    # Privilégie une valeur suivie de "g" si présente (ex. "1 barre (50 g)")
    match_g = re.search(r"(\d+(?:\.\d+)?)\s*g\b", s)
    if match_g:
        return float(match_g.group(1))
    match = re.search(r"(\d+(?:\.\d+)?)", s)
    return float(match.group(1)) if match else None


def _parse_ciqual_num(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).strip().lower().replace("\u00a0", " ")
    if not s or s in {"-", "nd", "traces"} or s.startswith("<"):
        return 0.0
    s = s.replace(",", ".")
    match = re.search(r"(\d+(?:\.\d+)?)", s)
    return float(match.group(1)) if match else 0.0


def _col_letter(n_cols: int) -> str:
    """1 -> A, 9 -> I, 14 -> N."""
    res = ""
    while n_cols > 0:
        n_cols, rem = divmod(n_cols - 1, 26)
        res = chr(65 + rem) + res
    return res


# ---------------------------------------------------------------------------
# Connexion & opérations Google Sheets
# ---------------------------------------------------------------------------
@st.cache_resource(ttl=3600)
def get_spreadsheet() -> gspread.Spreadsheet:
    if "gcp_service_account" not in st.secrets or "google_sheets" not in st.secrets:
        raise RuntimeError(
            "Configuration manquante dans secrets.toml : vérifiez [gcp_service_account] et [google_sheets]."
        )
    creds_info = dict(st.secrets["gcp_service_account"])
    if "private_key" in creds_info:
        creds_info["private_key"] = creds_info["private_key"].replace("\\n", "\n")
    credentials = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
    client = gspread.authorize(credentials)
    sheet_id = st.secrets["google_sheets"]["spreadsheet_id"].strip()
    return client.open_by_key(sheet_id)


def _ensure_worksheet(
    title: str, headers: list[str], seed_rows: list[list[Any]] | None = None
) -> gspread.Worksheet:
    sh = get_spreadsheet()
    created = False
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=1000, cols=max(len(headers), 10))
        created = True

    first_row = ws.row_values(1)
    if not first_row:
        ws.update(
            range_name=f"A1:{_col_letter(len(headers))}1",
            values=[headers],
            value_input_option="RAW",
        )
        if seed_rows:
            cleaned_seed = [[_clean_cell(c) for c in r] for r in seed_rows]
            ws.append_rows(cleaned_seed, value_input_option="RAW")
    elif created and seed_rows:
        cleaned_seed = [[_clean_cell(c) for c in r] for r in seed_rows]
        ws.append_rows(cleaned_seed, value_input_option="RAW")
    return ws


def _read_sheet_df(ws: gspread.Worksheet, expected_cols: list[str]) -> pd.DataFrame:
    """Lit un onglet en valeurs brutes (évite les pièges de formatage/locale)."""
    end_col = _col_letter(len(expected_cols))
    rows = ws.get(
        f"A:{end_col}",
        value_render_option="UNFORMATTED_VALUE",
        date_time_render_option="FORMATTED_STRING",
    )
    if not rows or len(rows) <= 1:
        return pd.DataFrame(columns=expected_cols)

    headers = [str(h).strip() for h in rows[0]]
    data_rows = []
    for r in rows[1:]:
        if not any(str(cell).strip() for cell in r):
            continue
        padded = list(r) + [""] * max(0, len(headers) - len(r))
        data_rows.append(padded[: len(headers)])

    if not data_rows:
        return pd.DataFrame(columns=expected_cols)

    df = pd.DataFrame(data_rows, columns=headers)
    for col in expected_cols:
        if col not in df.columns:
            df[col] = ""
    return df[expected_cols].copy()


@st.cache_data(ttl=120, show_spinner=False)
def load_journal() -> pd.DataFrame:
    ws = _ensure_worksheet(SHEET_JOURNAL, JOURNAL_COLS)
    df = _read_sheet_df(ws, JOURNAL_COLS)
    if df.empty:
        return df
    for col in ["quantite", "kcal_par_qte", "prot_par_qte", "calories", "proteines"]:
        df[col] = df[col].apply(_to_sheet_float)
    for col in ["id", "date", "horodatage", "type_entree", "code_source", "nom", "mode_etat", "unite", "notes"]:
        df[col] = df[col].fillna("").astype(str)
    return df


def append_journal_entry(entry: dict[str, Any]) -> None:
    ws = _ensure_worksheet(SHEET_JOURNAL, JOURNAL_COLS)
    row = [_clean_cell(entry.get(c, "")) for c in JOURNAL_COLS]
    ws.append_row(row, value_input_option="RAW")
    load_journal.clear()


def update_journal_entries(entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    ws = _ensure_worksheet(SHEET_JOURNAL, JOURNAL_COLS)
    id_col = ws.col_values(1)
    id_to_row = {val: idx for idx, val in enumerate(id_col, start=1) if idx > 1}
    end_col = _col_letter(len(JOURNAL_COLS))
    for entry in entries:
        row_idx = id_to_row.get(str(entry["id"]))
        if row_idx:
            row_values = [_clean_cell(entry.get(c, "")) for c in JOURNAL_COLS]
            ws.update(
                range_name=f"A{row_idx}:{end_col}{row_idx}",
                values=[row_values],
                value_input_option="RAW",
            )
    load_journal.clear()


def delete_journal_entries(entry_ids: list[str]) -> None:
    if not entry_ids:
        return
    ws = _ensure_worksheet(SHEET_JOURNAL, JOURNAL_COLS)
    id_col = ws.col_values(1)
    target_set = set(str(i) for i in entry_ids)
    # Suppression en ordre décroissant pour ne pas décaler les numéros de ligne
    rows_to_delete = sorted(
        (idx for idx, val in enumerate(id_col, start=1) if idx > 1 and val in target_set),
        reverse=True,
    )
    for row_idx in rows_to_delete:
        ws.delete_rows(row_idx)
    load_journal.clear()


@st.cache_data(ttl=120, show_spinner=False)
def load_config() -> dict[str, float]:
    seed = [
        ["objectif_calories", _clean_cell(DEFAULT_CONFIG["objectif_calories"]), datetime.now().isoformat(timespec="seconds")],
        ["objectif_proteines", _clean_cell(DEFAULT_CONFIG["objectif_proteines"]), datetime.now().isoformat(timespec="seconds")],
    ]
    ws = _ensure_worksheet(SHEET_CONFIG, CONFIG_COLS, seed_rows=seed)
    df = _read_sheet_df(ws, CONFIG_COLS)
    cfg = dict(DEFAULT_CONFIG)
    if df.empty:
        return cfg
    for _, rec in df.iterrows():
        cle = str(rec["cle"]).strip()
        if cle in cfg:
            val = _to_sheet_float(rec["valeur"])
            if val > 0:
                cfg[cle] = val
    return cfg


def save_config(objectif_calories: float, objectif_proteines: float) -> None:
    ws = _ensure_worksheet(SHEET_CONFIG, CONFIG_COLS)
    keys_col = ws.col_values(1)
    key_to_row = {val: idx for idx, val in enumerate(keys_col, start=1) if idx > 1}
    now_str = datetime.now().isoformat(timespec="seconds")
    for cle, valeur in [
        ("objectif_calories", float(objectif_calories)),
        ("objectif_proteines", float(objectif_proteines)),
    ]:
        if cle in key_to_row:
            r = key_to_row[cle]
            ws.update(
                range_name=f"A{r}:C{r}",
                values=[[cle, _clean_cell(valeur), now_str]],
                value_input_option="RAW",
            )
        else:
            ws.append_row([cle, _clean_cell(valeur), now_str], value_input_option="RAW")
    load_config.clear()


@st.cache_data(ttl=120, show_spinner=False)
def load_catalogue() -> pd.DataFrame:
    ws = _ensure_worksheet(SHEET_CATALOGUE, CATALOGUE_COLS, seed_rows=SEED_CATALOGUE)
    df = _read_sheet_df(ws, CATALOGUE_COLS)
    if df.empty:
        return df
    for col in ["poids_unite_g", "kcal_100g", "prot_100g", "kcal_unite", "prot_unite"]:
        df[col] = df[col].apply(_to_sheet_float)
    for col in ["code_source", "nom", "marque", "unite"]:
        df[col] = df[col].fillna("").astype(str)
    return df


def upsert_catalogue_item(item: dict[str, Any]) -> None:
    ws = _ensure_worksheet(SHEET_CATALOGUE, CATALOGUE_COLS, seed_rows=SEED_CATALOGUE)
    codes_col = ws.col_values(1)
    code_to_row = {val: idx for idx, val in enumerate(codes_col, start=1) if idx > 1}
    code = str(item["code_source"])
    row_vals = [_clean_cell(item.get(c, "")) for c in CATALOGUE_COLS]
    end_col = _col_letter(len(CATALOGUE_COLS))
    if code in code_to_row:
        r = code_to_row[code]
        ws.update(range_name=f"A{r}:{end_col}{r}", values=[row_vals], value_input_option="RAW")
    else:
        ws.append_row(row_vals, value_input_option="RAW")
    load_catalogue.clear()


def clear_all_sheets_cache() -> None:
    load_journal.clear()
    load_config.clear()
    load_catalogue.clear()


# ---------------------------------------------------------------------------
# Chargement de la table Ciqual locale
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def load_ciqual() -> tuple[pd.DataFrame, str]:
    data_dir = Path("data")
    candidates: list[Path] = []
    if data_dir.exists():
        candidates = sorted(
            [p for p in data_dir.iterdir() if p.suffix.lower() in {".xlsx", ".xls", ".csv"}],
            key=lambda p: ("ciqual" not in p.name.lower(), p.name.lower()),
        )

    for path in candidates:
        try:
            if path.suffix.lower() in {".xlsx", ".xls"}:
                raw = pd.read_excel(path, dtype=str)
            else:
                try:
                    raw = pd.read_csv(path, sep=";", dtype=str, encoding="utf-8-sig")
                except Exception:
                    raw = pd.read_csv(path, sep=",", dtype=str, encoding="latin-1")

            norm_cols = {c: normalize_text(c) for c in raw.columns}

            code_col = next((c for c, n in norm_cols.items() if "alim_code" in n), None)
            name_col = next((c for c, n in norm_cols.items() if "alim_nom_fr" in n), None)
            if name_col is None:
                name_col = next((c for c, n in norm_cols.items() if "nom" in n and "fr" in n), None)

            kcal_candidates = [c for c, n in norm_cols.items() if "energie" in n and "kcal" in n]
            kcal_col = next((c for c in kcal_candidates if "1169" in norm_cols[c]), None) or (
                kcal_candidates[0] if kcal_candidates else None
            )

            prot_candidates = [c for c, n in norm_cols.items() if "proteine" in n]
            prot_col = next(
                (c for c in prot_candidates if "jones" in norm_cols[c] or "g/100" in norm_cols[c]),
                None,
            ) or (prot_candidates[0] if prot_candidates else None)

            if name_col and kcal_col and prot_col:
                out = pd.DataFrame(
                    {
                        "code": raw[code_col].fillna("").astype(str)
                        if code_col
                        else pd.Series(range(len(raw))).astype(str),
                        "nom": raw[name_col].fillna("").astype(str).str.strip(),
                        "kcal_100g": raw[kcal_col].apply(_parse_ciqual_num),
                        "prot_100g": raw[prot_col].apply(_parse_ciqual_num),
                    }
                )
                out = out[out["nom"] != ""].reset_index(drop=True)
                out["nom_norm"] = out["nom"].apply(normalize_text)
                return out, f"Ciqual local ({path.name} — {len(out)} aliments)"
        except Exception:
            continue

    df_fb = pd.DataFrame(FALLBACK_CIQUAL, columns=["code", "nom", "kcal_100g", "prot_100g"])
    df_fb["nom_norm"] = df_fb["nom"].apply(normalize_text)
    return df_fb, "Jeu de démonstration (ajoutez ciqual_2025.xlsx dans data/)"


# ---------------------------------------------------------------------------
# Open Food Facts API (recherche par nom & code-barres)
# ---------------------------------------------------------------------------
def _get_off_headers() -> dict[str, str]:
    ua = "SuiviCaloriesStreamlit/1.0 (remplacer-par-votre-email@exemple.com)"
    if "open_food_facts" in st.secrets and "user_agent" in st.secrets["open_food_facts"]:
        ua = str(st.secrets["open_food_facts"]["user_agent"])
    return {"User-Agent": ua}


def _normalize_off_product(prod: dict[str, Any]) -> dict[str, Any] | None:
    if not prod:
        return None
    nutr = prod.get("nutriments") or {}
    nom = (prod.get("product_name_fr") or prod.get("product_name") or "").strip()
    if not nom:
        return None

    kcal_100g = _parse_float(nutr.get("energy-kcal_100g"))
    if kcal_100g is None:
        kj = _parse_float(nutr.get("energy-kj_100g"))
        if kj is None:
            kj = _parse_float(nutr.get("energy_100g"))
        kcal_100g = round(kj / 4.184, 1) if kj is not None else 0.0

    prot_100g = _parse_float(nutr.get("proteins_100g")) or 0.0

    serving_qty = _parse_float(prod.get("serving_quantity"))
    if serving_qty is None:
        serving_qty = _parse_float(prod.get("serving_size"))
    if serving_qty is None or serving_qty <= 0:
        serving_qty = 50.0

    kcal_serving = _parse_float(nutr.get("energy-kcal_serving"))
    prot_serving = _parse_float(nutr.get("proteins_serving"))

    return {
        "source": "Open Food Facts",
        "code_source": str(prod.get("code", "")).strip(),
        "nom": nom,
        "marque": str(prod.get("brands", "")).strip(),
        "unite": "unité",
        "poids_unite_g": round(float(serving_qty), 1),
        "kcal_100g": round(float(kcal_100g), 1),
        "prot_100g": round(float(prot_100g), 1),
        "kcal_unite": round(
            float(kcal_serving if kcal_serving is not None else kcal_100g * serving_qty / 100.0), 1
        ),
        "prot_unite": round(
            float(prot_serving if prot_serving is not None else prot_100g * serving_qty / 100.0), 1
        ),
    }


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_off_by_barcode(barcode: str) -> tuple[dict[str, Any] | None, str | None]:
    code = re.sub(r"\D", "", str(barcode))
    if len(code) < 8:
        return None, "Code-barres invalide (au moins 8 chiffres attendus)."
    url = f"https://world.openfoodfacts.org/api/v2/product/{code}.json"
    try:
        resp = requests.get(url, headers=_get_off_headers(), timeout=10)
        if resp.status_code == 429:
            return None, "Limite de requêtes Open Food Facts atteinte. Réessayez dans une minute."
        if resp.status_code != 200:
            return None, f"Erreur Open Food Facts (HTTP {resp.status_code})."
        data = resp.json()
        if data.get("status") != 1:
            return None, f"Aucun produit trouvé pour le code-barres {code}."
        item = _normalize_off_product(data.get("product", {}))
        if item is None:
            return None, "Produit trouvé mais fiche incomplète."
        return item, None
    except requests.RequestException as exc:
        return None, f"Erreur réseau Open Food Facts : {exc}"


@st.cache_data(ttl=3600, show_spinner=False)
def search_off_by_name(query: str, page_size: int = 12) -> tuple[list[dict[str, Any]], str | None]:
    q = str(query).strip()
    if len(q) < 2:
        return [], None
    url = "https://world.openfoodfacts.org/cgi/search.pl"
    params = {
        "search_terms": q,
        "search_simple": 1,
        "action": "process",
        "json": 1,
        "page_size": page_size,
        "lc": "fr",
        "fields": "code,product_name,product_name_fr,brands,serving_size,serving_quantity,nutriments",
    }
    try:
        resp = requests.get(url, params=params, headers=_get_off_headers(), timeout=10)
        if resp.status_code == 429:
            return [], "Limite de requêtes Open Food Facts atteinte. Réessayez dans une minute."
        if resp.status_code != 200:
            return [], f"Erreur Open Food Facts (HTTP {resp.status_code})."
        prods = resp.json().get("products", [])
        results = []
        for p in prods:
            item = _normalize_off_product(p)
            if item:
                results.append(item)
        return results, None
    except requests.RequestException as exc:
        return [], f"Erreur réseau Open Food Facts : {exc}"


# ---------------------------------------------------------------------------
# Décodage de code-barres depuis st.camera_input
# ---------------------------------------------------------------------------
def decode_barcode_from_bytes(image_bytes: bytes) -> str | None:
    if not PYZBAR_AVAILABLE:
        return None
    img = Image.open(io.BytesIO(image_bytes))
    gray = ImageOps.grayscale(img)
    contrast = ImageOps.autocontrast(gray)
    candidates = [
        img,
        gray,
        contrast,
        contrast.rotate(90, expand=True),
        contrast.rotate(270, expand=True),
    ]
    for candidate in candidates:
        decoded = zbar_decode(candidate)
        if decoded:
            for d in decoded:
                code = d.data.decode("utf-8", errors="ignore").strip()
                if code:
                    return code
    return None
