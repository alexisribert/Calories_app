from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import services as svc

st.set_page_config(
    page_title="Suivi Calories & Protéines",
    page_icon="🍽️",
    layout="wide",
)


# ---------------------------------------------------------------------------
# Protection optionnelle par mot de passe ([app_auth] dans secrets.toml)
# ---------------------------------------------------------------------------
def check_password() -> None:
    expected = st.secrets.get("app_auth", {}).get("password")
    if not expected:
        return
    if st.session_state.get("authenticated"):
        return
    st.title("🔒 Accès au journal")
    pwd = st.text_input("Mot de passe", type="password")
    if st.button("Se connecter", type="primary"):
        if pwd == expected:
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("Mot de passe incorrect.")
    st.stop()


check_password()

# ---------------------------------------------------------------------------
# Initialisation de l'état de session
# ---------------------------------------------------------------------------
if "selected_date" not in st.session_state:
    st.session_state["selected_date"] = date.today()
if "editor_version" not in st.session_state:
    st.session_state["editor_version"] = 0
if "off_search_results" not in st.session_state:
    st.session_state["off_search_results"] = []
if "barcode_result" not in st.session_state:
    st.session_state["barcode_result"] = None
if "last_scan_hash" not in st.session_state:
    st.session_state["last_scan_hash"] = None


def _shift_date(days: int) -> None:
    st.session_state["selected_date"] = st.session_state["selected_date"] + timedelta(days=days)


# ---------------------------------------------------------------------------
# Chargement des données persistantes (Google Sheets) + Ciqual
# ---------------------------------------------------------------------------
try:
    df_journal = svc.load_journal()
    config = svc.load_config()
    df_catalogue = svc.load_catalogue()
except Exception as exc:
    st.error(
        "Impossible de se connecter à Google Sheets. "
        "Vérifiez `secrets.toml`, le `spreadsheet_id` et le partage en mode **Éditeur** "
        "avec l'adresse `client_email` du compte de service."
    )
    st.exception(exc)
    st.stop()

df_ciqual, ciqual_status = svc.load_ciqual()

obj_kcal = float(config["objectif_calories"])
obj_prot = float(config["objectif_proteines"])

st.title("🍽️ Suivi Calories & Protéines")
tab_journal, tab_stats = st.tabs(["Journal & Objectifs", "📈 Statistiques"])


# ===========================================================================
# ONGLET 1 : JOURNAL, RECHERCHE & OBJECTIFS
# ===========================================================================
with tab_journal:
    # Barre de navigation de date + actualisation manuelle
    c_prev, c_date, c_next, c_sync = st.columns([0.8, 1.8, 0.8, 1.2])
    with c_prev:
        st.button("◀ Jour préc.", on_click=_shift_date, args=(-1,), use_container_width=True)
    with c_date:
        selected_date = st.date_input(
            "Date sélectionnée",
            key="selected_date",
            format="DD/MM/YYYY",
            label_visibility="collapsed",
        )
    with c_next:
        st.button("Jour suiv. ▶", on_click=_shift_date, args=(1,), use_container_width=True)
    with c_sync:
        if st.button("🔄 Actualiser Sheets", use_container_width=True):
            svc.clear_all_sheets_cache()
            st.session_state["editor_version"] += 1
            st.rerun()

    selected_date_str = selected_date.isoformat()
    df_day = df_journal[df_journal["date"] == selected_date_str].copy()

    total_kcal = float(df_day["calories"].sum()) if not df_day.empty else 0.0
    total_prot = float(df_day["proteines"].sum()) if not df_day.empty else 0.0
    pct_kcal = (total_kcal / obj_kcal * 100.0) if obj_kcal > 0 else 0.0
    pct_prot = (total_prot / obj_prot * 100.0) if obj_prot > 0 else 0.0

    # --- Totaux du jour & pourcentage des objectifs ---
    m1, m2 = st.columns(2)
    with m1:
        st.metric(
            label="Calories du jour",
            value=f"{total_kcal:.0f} kcal",
            delta=f"{total_kcal - obj_kcal:+.0f} kcal vs objectif ({obj_kcal:.0f})",
            delta_color="off",
        )
        st.progress(
            min(max(pct_kcal / 100.0, 0.0), 1.0),
            text=f"{pct_kcal:.1f} % de l'objectif journalier",
        )
    with m2:
        st.metric(
            label="Protéines du jour",
            value=f"{total_prot:.1f} g",
            delta=f"{total_prot - obj_prot:+.1f} g vs objectif ({obj_prot:.0f})",
            delta_color="off",
        )
        st.progress(
            min(max(pct_prot / 100.0, 0.0), 1.0),
            text=f"{pct_prot:.1f} % de l'objectif journalier",
        )

    # --- Zone de définition des objectifs journaliers (sauvegardés) ---
    with st.expander("🎯 Définir les objectifs journaliers (sauvegardés entre chaque session)"):
        with st.form("form_objectifs"):
            oc1, oc2, oc3 = st.columns([1.2, 1.2, 1.0])
            with oc1:
                new_obj_kcal = st.number_input(
                    "Objectif calories (kcal / jour)",
                    min_value=500.0,
                    max_value=10000.0,
                    value=obj_kcal,
                    step=50.0,
                )
            with oc2:
                new_obj_prot = st.number_input(
                    "Objectif protéines (g / jour)",
                    min_value=10.0,
                    max_value=500.0,
                    value=obj_prot,
                    step=5.0,
                )
            with oc3:
                st.write("")
                st.write("")
                save_obj = st.form_submit_button("💾 Sauvegarder", type="primary", use_container_width=True)
            if save_obj:
                svc.save_config(new_obj_kcal, new_obj_prot)
                st.success("Objectifs sauvegardés dans Google Sheets.")
                st.rerun()

    st.divider()

    # --- Zone d'ajout d'une entrée ---
    with st.container(border=True):
        st.subheader("➕ Ajouter une entrée")
        mode_ajout = st.radio(
            "Type d'ajout",
            ["🥣 Ingrédient (g, sec / cuit)", "📦 Produit complet (unités / code-barres)"],
            horizontal=True,
            label_visibility="collapsed",
        )

        # ---- CAS A : INGRÉDIENT (Ciqual, grammes sec ou cuit) ----
        if mode_ajout.startswith("🥣"):
            st.caption(f"Source ingrédients : {ciqual_status}")
            q_ing = st.text_input(
                "Rechercher un ingrédient",
                placeholder="Ex : riz, pâtes, blanc de poulet, flocons d'avoine, lentilles…",
            )
            tokens = svc.normalize_text(q_ing).split()
            if tokens:
                mask = np.ones(len(df_ciqual), dtype=bool)
                for tok in tokens:
                    mask &= df_ciqual["nom_norm"].str.contains(tok, regex=False, na=False)
                matches = df_ciqual[mask].head(30)
            else:
                matches = df_ciqual.head(30)

            if matches.empty:
                st.warning("Aucun ingrédient trouvé. Essayez un mot-clé plus court.")
            else:
                match_records = matches.to_dict("records")
                selected_idx = st.selectbox(
                    "Sélectionnez l'ingrédient",
                    range(len(match_records)),
                    format_func=lambda i: (
                        f"{match_records[i]['nom']}  —  "
                        f"{match_records[i]['kcal_100g']:.0f} kcal | "
                        f"{match_records[i]['prot_100g']:.1f} g prot (/100 g)"
                    ),
                )
                ing = match_records[selected_idx]
                fiche_cuite = svc.is_probably_cooked(ing["nom"])
                st.caption(
                    f"État détecté dans la fiche Ciqual : **{'cuit' if fiche_cuite else 'sec / cru'}**"
                )

                ic1, ic2, ic3 = st.columns([1.0, 1.0, 1.3])
                with ic1:
                    qte_g = st.number_input(
                        "Quantité (g)",
                        min_value=1.0,
                        max_value=5000.0,
                        value=100.0,
                        step=5.0,
                    )
                with ic2:
                    etat_pese = st.radio(
                        "Poids mesuré à l'état :",
                        ["Sec / cru", "Cuit"],
                        index=1 if fiche_cuite else 0,
                        horizontal=True,
                    )

                besoin_conversion = (etat_pese == "Cuit") != fiche_cuite
                ratio_cuit_sec = 1.0
                if besoin_conversion:
                    with ic3:
                        default_ratio = svc.guess_cooking_factor(ing["nom"])
                        preset_label = st.selectbox(
                            "Ratio poids cuit / poids sec (référence)",
                            list(svc.COOKING_PRESETS.keys()) + ["Personnalisé"],
                            index=0 if default_ratio == 1.0 else len(svc.COOKING_PRESETS),
                        )
                        if preset_label == "Personnalisé":
                            ratio_cuit_sec = st.number_input(
                                "Coefficient (poids cuit ÷ poids sec)",
                                min_value=0.3,
                                max_value=5.0,
                                value=float(default_ratio if default_ratio != 1.0 else 2.5),
                                step=0.05,
                            )
                        else:
                            ratio_cuit_sec = svc.COOKING_PRESETS[preset_label]

                    if etat_pese == "Cuit" and not fiche_cuite:
                        poids_equiv = qte_g / ratio_cuit_sec
                    else:
                        poids_equiv = qte_g * ratio_cuit_sec
                else:
                    poids_equiv = qte_g

                kcal_prev = round(poids_equiv * float(ing["kcal_100g"]) / 100.0, 1)
                prot_prev = round(poids_equiv * float(ing["prot_100g"]) / 100.0, 1)
                kcal_par_g = kcal_prev / qte_g if qte_g > 0 else 0.0
                prot_par_g = prot_prev / qte_g if qte_g > 0 else 0.0

                if besoin_conversion and ratio_cuit_sec != 1.0:
                    st.info(
                        f"Équivalent sur la base Ciqual : **{poids_equiv:.1f} g** "
                        f"(ratio {ratio_cuit_sec:.2f}) → **{kcal_prev:.0f} kcal** | **{prot_prev:.1f} g protéines**"
                    )
                else:
                    st.info(f"Aperçu : **{kcal_prev:.0f} kcal** | **{prot_prev:.1f} g protéines**")

                notes_ing = st.text_input("Note (optionnel)", placeholder="Ex : Déjeuner, dîner, collation…", key="notes_ing")
                if st.button("➕ Ajouter l'ingrédient", type="primary"):
                    svc.append_journal_entry(
                        {
                            "id": str(uuid.uuid4())[:8],
                            "date": selected_date_str,
                            "horodatage": datetime.now().isoformat(timespec="seconds"),
                            "type_entree": "ingredient",
                            "code_source": ing["code"],
                            "nom": ing["nom"],
                            "mode_etat": etat_pese,
                            "quantite": round(float(qte_g), 1),
                            "unite": "g",
                            "kcal_par_qte": round(kcal_par_g, 5),
                            "prot_par_qte": round(prot_par_g, 5),
                            "calories": kcal_prev,
                            "proteines": prot_prev,
                            "notes": notes_ing.strip(),
                        }
                    )
                    st.session_state["editor_version"] += 1
                    st.success(f"Ajouté : {ing['nom']} ({qte_g:.0f} g {etat_pese.lower()})")
                    st.rerun()

        # ---- CAS B : PRODUIT COMPLET (unités, nom, code-barres, caméra) ----
        else:
            mode_prod = st.radio(
                "Méthode de recherche",
                ["🔎 Par nom", "⌨️ Code-barres", "📷 Scanner caméra", "✍️ Saisie manuelle"],
                horizontal=True,
            )
            produit_actif: dict | None = None

            if mode_prod == "🔎 Par nom":
                p1, p2 = st.columns([3.0, 1.2])
                with p1:
                    q_prod = st.text_input(
                        "Nom du produit (favoris / œuf / pain de mie / marque…)",
                        placeholder="Ex : œuf, snickers, pain de mie, skyr…",
                    )
                with p2:
                    st.write("")
                    st.write("")
                    btn_off = st.button("Chercher sur OFF", use_container_width=True)

                if btn_off and q_prod.strip():
                    with st.spinner("Recherche sur Open Food Facts…"):
                        off_res, err = svc.search_off_by_name(q_prod.strip())
                    if err:
                        st.warning(err)
                    st.session_state["off_search_results"] = off_res

                # Filtre instantané dans les favoris/unitaires Google Sheets
                fav_results = []
                if not df_catalogue.empty:
                    q_norm = svc.normalize_text(q_prod)
                    for _, r in df_catalogue.iterrows():
                        haystack = svc.normalize_text(f"{r['nom']} {r['marque']} {r['unite']}")
                        if not q_norm or all(t in haystack for t in q_norm.split()):
                            fav_results.append(
                                {
                                    "source": "Favori Sheets",
                                    "code_source": str(r["code_source"]),
                                    "nom": str(r["nom"]),
                                    "marque": str(r["marque"]),
                                    "unite": str(r["unite"]) or "unité",
                                    "poids_unite_g": float(r["poids_unite_g"]),
                                    "kcal_100g": float(r["kcal_100g"]),
                                    "prot_100g": float(r["prot_100g"]),
                                    "kcal_unite": float(r["kcal_unite"]),
                                    "prot_unite": float(r["prot_unite"]),
                                }
                            )

                combined = fav_results + st.session_state["off_search_results"]
                if combined:
                    sel_p_idx = st.selectbox(
                        "Produits trouvés",
                        range(len(combined)),
                        format_func=lambda i: (
                            f"[{combined[i]['source']}] {combined[i]['nom']}"
                            + (f" ({combined[i]['marque']})" if combined[i]["marque"] else "")
                            + f" — {combined[i]['kcal_unite']:.0f} kcal / {combined[i]['unite']}"
                        ),
                    )
                    produit_actif = combined[sel_p_idx]
                else:
                    st.caption("Aucun produit affiché. Lancez une recherche sur Open Food Facts ou ajoutez-le manuellement.")

            elif mode_prod == "⌨️ Code-barres":
                bc1, bc2 = st.columns([3.0, 1.2])
                with bc1:
                    bc_input = st.text_input("Numéro du code-barres (EAN-8 / EAN-13)", placeholder="Ex : 5000159461122")
                with bc2:
                    st.write("")
                    st.write("")
                    btn_bc = st.button("Trouver le produit", use_container_width=True)

                if btn_bc and bc_input.strip():
                    code_clean = "".join(ch for ch in bc_input if ch.isdigit())
                    local_hit = (
                        df_catalogue[df_catalogue["code_source"] == code_clean]
                        if not df_catalogue.empty
                        else pd.DataFrame()
                    )
                    if not local_hit.empty:
                        r = local_hit.iloc[0]
                        st.session_state["barcode_result"] = {
                            "source": "Favori Sheets",
                            "code_source": code_clean,
                            "nom": str(r["nom"]),
                            "marque": str(r["marque"]),
                            "unite": str(r["unite"]) or "unité",
                            "poids_unite_g": float(r["poids_unite_g"]),
                            "kcal_100g": float(r["kcal_100g"]),
                            "prot_100g": float(r["prot_100g"]),
                            "kcal_unite": float(r["kcal_unite"]),
                            "prot_unite": float(r["prot_unite"]),
                        }
                    else:
                        with st.spinner("Interrogation d'Open Food Facts…"):
                            item, err = svc.fetch_off_by_barcode(code_clean)
                        if err:
                            st.warning(err)
                            st.session_state["barcode_result"] = None
                        else:
                            st.session_state["barcode_result"] = item
                produit_actif = st.session_state["barcode_result"]

            elif mode_prod == "📷 Scanner caméra":
                if not svc.PYZBAR_AVAILABLE:
                    st.warning(
                        "La librairie système `libzbar0` n'est pas disponible sur cet environnement. "
                        "Utilisez l'onglet **⌨️ Code-barres** (vérifiez `packages.txt` sur Streamlit Cloud)."
                    )
                else:
                    st.caption(
                        "Placez le code-barres bien à plat et net dans le cadre. "
                        "La caméra fonctionne en HTTPS (automatique sur Streamlit Community Cloud)."
                    )
                    cam_img = st.camera_input("Prendre une photo du code-barres")
                    if cam_img is not None:
                        raw_bytes = cam_img.getvalue()
                        img_hash = hashlib.md5(raw_bytes).hexdigest()
                        if img_hash != st.session_state["last_scan_hash"]:
                            st.session_state["last_scan_hash"] = img_hash
                            detected = svc.decode_barcode_from_bytes(raw_bytes)
                            if detected:
                                st.success(f"Code-barres détecté : **{detected}**")
                                local_hit = (
                                    df_catalogue[df_catalogue["code_source"] == detected]
                                    if not df_catalogue.empty
                                    else pd.DataFrame()
                                )
                                if not local_hit.empty:
                                    r = local_hit.iloc[0]
                                    st.session_state["barcode_result"] = {
                                        "source": "Favori Sheets",
                                        "code_source": detected,
                                        "nom": str(r["nom"]),
                                        "marque": str(r["marque"]),
                                        "unite": str(r["unite"]) or "unité",
                                        "poids_unite_g": float(r["poids_unite_g"]),
                                        "kcal_100g": float(r["kcal_100g"]),
                                        "prot_100g": float(r["prot_100g"]),
                                        "kcal_unite": float(r["kcal_unite"]),
                                        "prot_unite": float(r["prot_unite"]),
                                    }
                                else:
                                    with st.spinner("Recherche du produit scanné…"):
                                        item, err = svc.fetch_off_by_barcode(detected)
                                    if err:
                                        st.warning(err)
                                        st.session_state["barcode_result"] = None
                                    else:
                                        st.session_state["barcode_result"] = item
                            else:
                                st.warning(
                                    "Aucun code-barres lisible sur cette photo. "
                                    "Rapprochez l'objectif ou saisissez le numéro manuellement."
                                )
                produit_actif = st.session_state["barcode_result"]

            else:  # Saisie manuelle
                produit_actif = {
                    "source": "Manuel",
                    "code_source": f"MAN-{str(uuid.uuid4())[:6].upper()}",
                    "nom": "",
                    "marque": "",
                    "unite": "unité",
                    "poids_unite_g": 50.0,
                    "kcal_100g": 0.0,
                    "prot_100g": 0.0,
                    "kcal_unite": 100.0,
                    "prot_unite": 5.0,
                }

            # Formulaire final d'ajout du produit complet en unités
            if produit_actif is not None:
                st.markdown("---")
                if produit_actif["kcal_100g"] > 0:
                    st.caption(
                        f"Valeurs référence / 100 g : **{produit_actif['kcal_100g']:.0f} kcal** | "
                        f"**{produit_actif['prot_100g']:.1f} g protéines**"
                    )
                pf_key = f"{produit_actif['source']}_{produit_actif['code_source']}"

                u1, u2, u3 = st.columns([2.0, 1.0, 1.0])
                with u1:
                    p_nom = st.text_input("Nom du produit", value=produit_actif["nom"], key=f"pnom_{pf_key}")
                with u2:
                    p_unite = st.text_input(
                        "Libellé de l'unité",
                        value=produit_actif["unite"],
                        help="Ex : barre, tranche, œuf, pot, biscuit, unité…",
                        key=f"puni_{pf_key}",
                    )
                with u3:
                    p_nb = st.number_input(
                        "Nombre d'unités",
                        min_value=0.25,
                        max_value=50.0,
                        value=1.0,
                        step=0.5,
                        key=f"pnb_{pf_key}",
                    )

                mode_macro = st.radio(
                    "Calcul par unité",
                    ["Depuis poids d'une unité (g) et /100 g", "Valeurs directes par unité"],
                    index=0 if produit_actif["kcal_100g"] > 0 else 1,
                    horizontal=True,
                    key=f"pmode_{pf_key}",
                )

                if mode_macro.startswith("Depuis") and produit_actif["kcal_100g"] > 0:
                    p_poids_u = st.number_input(
                        "Poids d'une unité (g)",
                        min_value=1.0,
                        max_value=2000.0,
                        value=max(float(produit_actif["poids_unite_g"]), 1.0),
                        step=1.0,
                        key=f"ppg_{pf_key}",
                    )
                    kcal_u = round(produit_actif["kcal_100g"] * p_poids_u / 100.0, 1)
                    prot_u = round(produit_actif["prot_100g"] * p_poids_u / 100.0, 1)
                else:
                    mc1, mc2, mc3 = st.columns(3)
                    with mc1:
                        p_poids_u = st.number_input(
                            "Poids d'une unité (g, info)",
                            min_value=0.0,
                            max_value=2000.0,
                            value=float(produit_actif["poids_unite_g"]),
                            step=1.0,
                            key=f"ppgd_{pf_key}",
                        )
                    with mc2:
                        kcal_u = st.number_input(
                            "Calories / unité (kcal)",
                            min_value=0.0,
                            max_value=5000.0,
                            value=float(produit_actif["kcal_unite"]),
                            step=1.0,
                            key=f"pkcal_{pf_key}",
                        )
                    with mc3:
                        prot_u = st.number_input(
                            "Protéines / unité (g)",
                            min_value=0.0,
                            max_value=500.0,
                            value=float(produit_actif["prot_unite"]),
                            step=0.5,
                            key=f"pprot_{pf_key}",
                        )

                kcal_total_p = round(kcal_u * p_nb, 1)
                prot_total_p = round(prot_u * p_nb, 1)
                st.info(
                    f"Aperçu ({p_nb:g} × {p_unite}) : **{kcal_total_p:.0f} kcal** | "
                    f"**{prot_total_p:.1f} g protéines**"
                )

                notes_p = st.text_input("Note (optionnel)", placeholder="Ex : Collation, petit-déjeuner…", key=f"pnote_{pf_key}")
                save_fav = st.checkbox(
                    "⭐ Enregistrer / mettre à jour ce produit dans mes favoris (Google Sheets)",
                    value=(produit_actif["source"] != "Favori Sheets"),
                    key=f"pfav_{pf_key}",
                )

                if st.button("➕ Ajouter le produit", type="primary", key=f"padd_{pf_key}"):
                    if not p_nom.strip():
                        st.error("Renseignez le nom du produit.")
                    else:
                        if save_fav:
                            k100 = (
                                produit_actif["kcal_100g"]
                                if produit_actif["kcal_100g"] > 0
                                else (kcal_u * 100.0 / p_poids_u if p_poids_u > 0 else 0.0)
                            )
                            p100 = (
                                produit_actif["prot_100g"]
                                if produit_actif["prot_100g"] > 0
                                else (prot_u * 100.0 / p_poids_u if p_poids_u > 0 else 0.0)
                            )
                            svc.upsert_catalogue_item(
                                {
                                    "code_source": produit_actif["code_source"],
                                    "nom": p_nom.strip(),
                                    "marque": produit_actif["marque"],
                                    "unite": p_unite.strip() or "unité",
                                    "poids_unite_g": round(float(p_poids_u), 1),
                                    "kcal_100g": round(float(k100), 1),
                                    "prot_100g": round(float(p100), 1),
                                    "kcal_unite": round(float(kcal_u), 1),
                                    "prot_unite": round(float(prot_u), 1),
                                }
                            )
                        svc.append_journal_entry(
                            {
                                "id": str(uuid.uuid4())[:8],
                                "date": selected_date_str,
                                "horodatage": datetime.now().isoformat(timespec="seconds"),
                                "type_entree": "produit",
                                "code_source": produit_actif["code_source"],
                                "nom": p_nom.strip(),
                                "mode_etat": "Unité",
                                "quantite": round(float(p_nb), 2),
                                "unite": p_unite.strip() or "unité",
                                "kcal_par_qte": round(float(kcal_u), 5),
                                "prot_par_qte": round(float(prot_u), 5),
                                "calories": kcal_total_p,
                                "proteines": prot_total_p,
                                "notes": notes_p.strip(),
                            }
                        )
                        st.session_state["editor_version"] += 1
                        st.success(f"Ajouté : {p_nb:g} {p_unite} — {p_nom.strip()}")
                        st.rerun()

    st.divider()

    # --- Tableau des entrées de la journée (modifier / supprimer) ---
    st.subheader(f"📋 Entrées du {selected_date.strftime('%d/%m/%Y')}")
    if df_day.empty:
        st.info("Aucune entrée enregistrée pour cette journée.")
    else:
        st.caption(
            "Double-cliquez sur une cellule pour modifier la quantité (les macros se recalculent "
            "automatiquement) ou ajuster directement les calories/protéines. Cochez **Supprimer** "
            "puis validez."
        )
        df_view = df_day[["id", "nom", "mode_etat", "quantite", "unite", "calories", "proteines", "notes"]].copy()
        df_view.insert(0, "supprimer", False)
        df_view = df_view.set_index("id")

        edited_df = st.data_editor(
            df_view,
            num_rows="fixed",
            use_container_width=True,
            key=f"editor_{selected_date_str}_{st.session_state['editor_version']}",
            column_config={
                "supprimer": st.column_config.CheckboxColumn("Supprimer", default=False),
                "nom": st.column_config.TextColumn("Aliment / Produit", required=True),
                "mode_etat": st.column_config.TextColumn("État", disabled=True),
                "quantite": st.column_config.NumberColumn("Quantité", min_value=0.01, step=0.5, format="%.2f"),
                "unite": st.column_config.TextColumn("Unité"),
                "calories": st.column_config.NumberColumn("Calories (kcal)", min_value=0.0, step=1.0, format="%.1f"),
                "proteines": st.column_config.NumberColumn("Protéines (g)", min_value=0.0, step=0.5, format="%.1f"),
                "notes": st.column_config.TextColumn("Notes"),
            },
        )

        if st.button("💾 Enregistrer les modifications / suppressions", type="primary"):
            orig_map = df_day.set_index("id").to_dict("index")
            ids_to_delete: list[str] = []
            rows_to_update: list[dict] = []

            for entry_id, row in edited_df.iterrows():
                eid = str(entry_id)
                if eid not in orig_map:
                    continue
                if bool(row["supprimer"]):
                    ids_to_delete.append(eid)
                    continue

                orig = orig_map[eid]
                new_nom = str(row["nom"]).strip() or orig["nom"]
                new_unite = str(row["unite"]).strip() or orig["unite"]
                new_notes = str(row["notes"]).strip()
                new_qte = float(row["quantite"])
                new_kcal = float(row["calories"])
                new_prot = float(row["proteines"])

                old_qte = float(orig["quantite"])
                old_kcal = float(orig["calories"])
                old_prot = float(orig["proteines"])
                kcal_pq = float(orig["kcal_par_qte"])
                prot_pq = float(orig["prot_par_qte"])

                qte_changed = abs(new_qte - old_qte) > 1e-6
                kcal_changed = abs(new_kcal - old_kcal) > 1e-6
                prot_changed = abs(new_prot - old_prot) > 1e-6

                # Recalcul proportionnel si la quantité seule a changé
                if qte_changed and not kcal_changed:
                    new_kcal = round(new_qte * kcal_pq, 1)
                elif kcal_changed and new_qte > 0:
                    kcal_pq = round(new_kcal / new_qte, 5)

                if qte_changed and not prot_changed:
                    new_prot = round(new_qte * prot_pq, 1)
                elif prot_changed and new_qte > 0:
                    prot_pq = round(new_prot / new_qte, 5)

                changed = (
                    qte_changed
                    or kcal_changed
                    or prot_changed
                    or new_nom != orig["nom"]
                    or new_unite != orig["unite"]
                    or new_notes != orig["notes"]
                )
                if changed:
                    rows_to_update.append(
                        {
                            "id": eid,
                            "date": orig["date"],
                            "horodatage": orig["horodatage"],
                            "type_entree": orig["type_entree"],
                            "code_source": orig["code_source"],
                            "nom": new_nom,
                            "mode_etat": orig["mode_etat"],
                            "quantite": new_qte,
                            "unite": new_unite,
                            "kcal_par_qte": kcal_pq,
                            "prot_par_qte": prot_pq,
                            "calories": new_kcal,
                            "proteines": new_prot,
                            "notes": new_notes,
                        }
                    )

            if rows_to_update:
                svc.update_journal_entries(rows_to_update)
            if ids_to_delete:
                svc.delete_journal_entries(ids_to_delete)

            if rows_to_update or ids_to_delete:
                st.session_state["editor_version"] += 1
                st.success(f"{len(rows_to_update)} modifiée(s), {len(ids_to_delete)} supprimée(s).")
                st.rerun()
            else:
                st.info("Aucune modification détectée.")


# ===========================================================================
# ONGLET 2 : STATISTIQUES & GRAPHIQUES FAÇON APPLI BOURSIÈRE
# ===========================================================================
with tab_stats:
    if df_journal.empty:
        st.info("Ajoutez quelques entrées dans l'onglet **Journal & Objectifs** pour afficher les statistiques.")
    else:
        df_s = df_journal.copy()
        df_s["date_dt"] = pd.to_datetime(df_s["date"], errors="coerce")
        df_s = df_s.dropna(subset=["date_dt"])

        daily_all = (
            df_s.groupby("date_dt", as_index=False)
            .agg(
                calories=("calories", "sum"),
                proteines=("proteines", "sum"),
                nb_entrees=("id", "count"),
            )
            .sort_values("date_dt")
        )

        # Contrôles style appli boursière
        sc1, sc2, sc3 = st.columns([1.7, 1.2, 1.2])
        with sc1:
            periode = st.radio(
                "Horizon",
                ["7J", "1M", "3M", "6M", "1A", "MAX"],
                index=1,
                horizontal=True,
            )
        with sc2:
            granularite = st.radio(
                "Granularité",
                ["Jour", "Semaine", "Mois"],
                horizontal=True,
            )
        with sc3:
            metrique = st.radio(
                "Courbe principale",
                ["Calories (kcal)", "Protéines (g)"],
                horizontal=True,
            )

        opt1, opt2 = st.columns(2)
        with opt1:
            include_zeros = st.checkbox("Inclure les jours sans saisie (0)", value=False)
        with opt2:
            show_ma = st.checkbox("Afficher la moyenne mobile", value=True)

        end_dt = max(daily_all["date_dt"].max(), pd.Timestamp(date.today()))
        offsets = {"7J": 6, "1M": 29, "3M": 89, "6M": 181, "1A": 364}
        if periode == "MAX":
            start_dt = daily_all["date_dt"].min()
        else:
            start_dt = end_dt - pd.Timedelta(days=offsets[periode])

        df_win = daily_all[(daily_all["date_dt"] >= start_dt) & (daily_all["date_dt"] <= end_dt)].copy()
        if include_zeros:
            full_idx = pd.date_range(start=start_dt, end=end_dt, freq="D")
            df_win = (
                df_win.set_index("date_dt")
                .reindex(full_idx, fill_value=0.0)
                .rename_axis("date_dt")
                .reset_index()
            )
            df_win["nb_entrees"] = df_win["nb_entrees"].astype(int)

        if df_win.empty:
            st.warning("Aucune donnée sur cette période.")
        else:
            # Période précédente pour calcul du delta façon ticker boursier
            prev_delta_text = None
            if periode != "MAX":
                win_len = offsets[periode] + 1
                prev_start = start_dt - pd.Timedelta(days=win_len)
                prev_end = start_dt - pd.Timedelta(days=1)
                df_prev = daily_all[(daily_all["date_dt"] >= prev_start) & (daily_all["date_dt"] <= prev_end)]
                if not df_prev.empty:
                    col_main = "calories" if metrique.startswith("Calories") else "proteines"
                    prev_avg = float(df_prev[col_main].mean())
                    cur_avg = float(df_win[col_main].mean())
                    prev_delta_text = f"{cur_avg - prev_avg:+.1f} vs période préc."

            # Agrégation selon granularité (moyenne journalière sur semaine/mois)
            if granularite == "Jour":
                plot_df = df_win.rename(columns={"date_dt": "periode_dt"}).copy()
                plot_df["kcal_total"] = plot_df["calories"]
                plot_df["prot_total"] = plot_df["proteines"]
                ma_window = 7
                ma_label = "MM 7j"
                x_fmt = "%d/%m/%Y"
                unit_suffix = ""
            elif granularite == "Semaine":
                tmp = df_win.copy()
                tmp["periode_dt"] = tmp["date_dt"] - pd.to_timedelta(tmp["date_dt"].dt.weekday, unit="D")
                plot_df = tmp.groupby("periode_dt", as_index=False).agg(
                    calories=("calories", "mean"),
                    proteines=("proteines", "mean"),
                    kcal_total=("calories", "sum"),
                    prot_total=("proteines", "sum"),
                    nb_entrees=("nb_entrees", "sum"),
                )
                ma_window = 4
                ma_label = "MM 4 sem."
                x_fmt = "Sem. %d/%m"
                unit_suffix = " (moy./j)"
            else:
                tmp = df_win.copy()
                tmp["periode_dt"] = tmp["date_dt"].dt.to_period("M").dt.to_timestamp()
                plot_df = tmp.groupby("periode_dt", as_index=False).agg(
                    calories=("calories", "mean"),
                    proteines=("proteines", "mean"),
                    kcal_total=("calories", "sum"),
                    prot_total=("proteines", "sum"),
                    nb_entrees=("nb_entrees", "sum"),
                )
                ma_window = 3
                ma_label = "MM 3 mois"
                x_fmt = "%b %Y"
                unit_suffix = " (moy./j)"

            plot_df = plot_df.sort_values("periode_dt")

            is_kcal = metrique.startswith("Calories")
            main_col, sub_col = ("calories", "proteines") if is_kcal else ("proteines", "calories")
            main_target, sub_target = (obj_kcal, obj_prot) if is_kcal else (obj_prot, obj_kcal)
            main_unit, sub_unit = ("kcal", "g") if is_kcal else ("g", "kcal")
            main_color = "#00B4D8" if is_kcal else "#10B981"
            main_fill = "rgba(0, 180, 216, 0.14)" if is_kcal else "rgba(16, 185, 129, 0.14)"

            logged_days = df_win[df_win["nb_entrees"] > 0]
            avg_main = float(df_win[main_col].mean())
            last_main = float(df_win[main_col].iloc[-1])
            if is_kcal:
                in_target = logged_days[
                    (logged_days["calories"] >= 0.9 * obj_kcal) & (logged_days["calories"] <= 1.1 * obj_kcal)
                ]
                target_help = "Jours renseignés compris entre 90 % et 110 % de l'objectif calorique."
            else:
                in_target = logged_days[logged_days["proteines"] >= 0.9 * obj_prot]
                target_help = "Jours renseignés à au moins 90 % de l'objectif protéines."
            pct_days_ok = (len(in_target) / len(logged_days) * 100.0) if len(logged_days) > 0 else 0.0

            k1, k2, k3, k4 = st.columns(4)
            with k1:
                st.metric(
                    f"Moyenne / jour ({periode})",
                    f"{avg_main:.0f} {main_unit}",
                    delta=prev_delta_text,
                    delta_color="off",
                )
            with k2:
                st.metric(
                    "Dernier jour affiché",
                    f"{last_main:.0f} {main_unit}",
                    delta=f"{last_main - main_target:+.0f} {main_unit} vs obj.",
                    delta_color="off",
                )
            with k3:
                st.metric("Jours dans la cible", f"{pct_days_ok:.0f} %", help=target_help)
            with k4:
                st.metric("Jours suivis", f"{len(logged_days)}")

            # Graphique dual-panel façon appli boursière (courbe + moyenne mobile / barres type volume)
            fig = make_subplots(
                rows=2,
                cols=1,
                shared_xaxes=True,
                vertical_spacing=0.08,
                row_heights=[0.70, 0.30],
                subplot_titles=(
                    f"Évolution {metrique}{unit_suffix}",
                    f"{'Protéines (g)' if is_kcal else 'Calories (kcal)'}{unit_suffix}",
                ),
            )

            fig.add_trace(
                go.Scatter(
                    x=plot_df["periode_dt"],
                    y=plot_df[main_col],
                    mode="lines+markers",
                    name=f"{metrique}{unit_suffix}",
                    line=dict(color=main_color, width=2.4),
                    marker=dict(size=6),
                    fill="tozeroy",
                    fillcolor=main_fill,
                    hovertemplate=f"%{{y:.1f}} {main_unit}<extra>{main_unit}</extra>",
                ),
                row=1,
                col=1,
            )

            if show_ma and len(plot_df) >= 2:
                ma_vals = plot_df[main_col].rolling(window=ma_window, min_periods=1).mean()
                fig.add_trace(
                    go.Scatter(
                        x=plot_df["periode_dt"],
                        y=ma_vals,
                        mode="lines",
                        name=ma_label,
                        line=dict(color="#F59E0B", width=1.8, dash="solid"),
                        hovertemplate=f"%{{y:.1f}} {main_unit}<extra>{ma_label}</extra>",
                    ),
                    row=1,
                    col=1,
                )

            fig.add_hline(
                y=main_target,
                line_dash="dash",
                line_color="#EF4444",
                line_width=1.4,
                annotation_text=f"Objectif ({main_target:.0f} {main_unit})",
                annotation_position="top left",
                row=1,
                col=1,
            )

            # Couleur type "volume" : vert si cible atteinte, gris/orange sinon
            if is_kcal:
                bar_colors = ["#10B981" if v >= 0.9 * sub_target else "#64748B" for v in plot_df[sub_col]]
            else:
                bar_colors = [
                    "#10B981" if (0.9 * sub_target <= v <= 1.1 * sub_target) else "#F59E0B"
                    for v in plot_df[sub_col]
                ]

            fig.add_trace(
                go.Bar(
                    x=plot_df["periode_dt"],
                    y=plot_df[sub_col],
                    name=f"{'Protéines' if is_kcal else 'Calories'}{unit_suffix}",
                    marker_color=bar_colors,
                    hovertemplate=f"%{{y:.1f}} {sub_unit}<extra>{sub_unit}</extra>",
                ),
                row=2,
                col=1,
            )

            fig.add_hline(
                y=sub_target,
                line_dash="dot",
                line_color="#94A3B8",
                line_width=1.1,
                row=2,
                col=1,
            )

            fig.update_layout(
                height=560,
                hovermode="x unified",
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                legend=dict(orientation="h", yanchor="bottom", y=1.03, xanchor="right", x=1),
                margin=dict(l=10, r=10, t=55, b=10),
            )
            fig.update_xaxes(tickformat=x_fmt, showgrid=True, gridcolor="rgba(148,163,184,0.18)")
            fig.update_yaxes(showgrid=True, gridcolor="rgba(148,163,184,0.18)")

            st.plotly_chart(fig, use_container_width=True)

            with st.expander("📄 Tableau détaillé & export CSV"):
                tbl = plot_df.copy()
                tbl["Période"] = tbl["periode_dt"].dt.strftime("%Y-%m-%d")
                tbl["% Obj kcal"] = (tbl["calories"] / obj_kcal * 100.0).round(1) if obj_kcal > 0 else 0.0
                tbl["% Obj prot"] = (tbl["proteines"] / obj_prot * 100.0).round(1) if obj_prot > 0 else 0.0
                display_tbl = tbl[
                    ["Période", "calories", "% Obj kcal", "proteines", "% Obj prot", "nb_entrees"]
                ].rename(
                    columns={
                        "calories": f"Calories{unit_suffix}",
                        "proteines": f"Protéines (g){unit_suffix}",
                        "nb_entrees": "Nb entrées",
                    }
                ).sort_values("Période", ascending=False)
                st.dataframe(display_tbl, use_container_width=True, hide_index=True)

                st.download_button(
                    "⬇️ Exporter l'historique complet (CSV)",
                    data=df_journal.to_csv(index=False).encode("utf-8-sig"),
                    file_name="historique_calories.csv",
                    mime="text/csv",
                )
