"""Path of Exile 2 Ctrl+C clipboard item parser (English & Spanish) + hybrid price evaluator."""

from __future__ import annotations

import re
import urllib.parse
from typing import Optional

from .models import ClipboardPriceResult, ParsedClipboardItem, format_price
from .pricing import PriceCatalog
from .trade_api import PoE2TradeClient

_SECTION_SEP = "--------"
_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")

_RARITY_MAP: dict[str, str] = {
    "normal": "Normal",
    "magic": "Magic",
    "mágico": "Magic",
    "magico": "Magic",
    "rare": "Rare",
    "raro": "Rare",
    "unique": "Unique",
    "único": "Unique",
    "unico": "Unique",
    "currency": "Currency",
    "objetos monetarios": "Currency",
    "objeto monetario": "Currency",
    "divisa": "Currency",
    "moneda": "Currency",
    "gem": "Gem",
    "gema": "Gem",
}

# Common Spanish -> English PoE 2 Currency & Ritual item translations for instant catalog matching
_ES_TO_EN_NAMES: dict[str, str] = {
    "orbe exaltado": "Exalted Orb",
    "orbe divino": "Divine Orb",
    "orbe del caos": "Chaos Orb",
    "orbe de alquimia": "Orb of Alchemy",
    "orbe vaal": "Vaal Orb",
    "orbe regio": "Regal Orb",
    "orbe de transmutación": "Orb of Transmutation",
    "orbe de aumento": "Orb of Augmentation",
    "orbe de anulación": "Orb of Annulment",
    "orbe de azar": "Orb of Chance",
    "orbe de fractura": "Fracturing Orb",
    "espejo de kalandra": "Mirror of Kalandra",
    "orbe de artífice": "Artificer's Orb",
    "prisma del tallador de gemas": "Gemcutter's Prism",
    "piedra de afilar de herrero": "Blacksmith's Whetstone",
    "chatarra de armero": "Armourer's Scrap",
    "buril de arcanista": "Arcanist's Etcher",
    "orbe de joyero menor": "Lesser Jeweller's Orb",
    "orbe de joyero mayor": "Greater Jeweller's Orb",
    "orbe de joyero perfecto": "Perfect Jeweller's Orb",
    "pergamino de sabiduría": "Scroll of Wisdom",
    "audiencia con el rey": "An Audience with the King",
    "presagio de luz": "Omen of Light",
    "presagio de tallado": "Omen of Whittling",
    "presagio de borrado siniestro": "Omen of Sinistral Erasure",
    "presagio de borrado diestro": "Omen of Dextral Erasure",
    "presagio de anulación siniestra": "Omen of Sinistral Annulment",
    "presagio de anulación diestra": "Omen of Dextral Annulment",
    "presagio de exaltación siniestra": "Omen of Sinistral Exaltation",
    "presagio de exaltación diestra": "Omen of Dextral Exaltation",
    "presagio de exaltación mayor": "Omen of Greater Exaltation",
    "presagio de mejora": "Omen of Amelioration",
    "presagio de refresco": "Omen of Refreshment",
    "presagio de resurgimiento": "Omen of Resurgence",
}

_PROP_KEY_MAP: dict[str, str] = {
    "armour": "Armour",
    "armadura": "Armour",
    "evasion rating": "Evasion Rating",
    "índice de evasión": "Evasion Rating",
    "indice de evasion": "Evasion Rating",
    "energy shield": "Energy Shield",
    "escudo de energía": "Energy Shield",
    "escudo de energia": "Energy Shield",
    "physical damage": "Physical Damage",
    "daño físico": "Physical Damage",
    "dano fisico": "Physical Damage",
    "elemental damage": "Elemental Damage",
    "daño elemental": "Elemental Damage",
    "chaos damage": "Chaos Damage",
    "daño de caos": "Chaos Damage",
    "critical hit chance": "Critical Hit Chance",
    "probabilidad de impacto crítico": "Critical Hit Chance",
    "attacks per second": "Attacks per Second",
    "ataques por segundo": "Attacks per Second",
    "block chance": "Block chance",
    "probabilidad de bloqueo": "Block chance",
    "spirit": "Spirit",
    "espíritu": "Spirit",
    "waystone tier": "Waystone Tier",
    "grado de piedra de camino": "Waystone Tier",
    "area level": "Area Level",
    "nivel de área": "Area Level",
}


_MOD_TAG_SUFFIX_RE = re.compile(
    r"\s*\((?:implicit|implícito|implicito|enchant|encantamiento|rune|runa|fractured|fracturado|desecrated|crafted|scourge)\)\s*$",
    flags=re.I,
)
_GRANTS_SKILL_RE = re.compile(
    r"^(?:grants\s+skill|otorga\s+la\s+habilidad)\s*:\s*(?:(?:level|nivel)\s*(\d+)\s+)?(.+?)(?:\s*\((?:max\s+level|nivel\s+m[aá]ximo)\s*(\d+)\))?\s*$",
    flags=re.I,
)
_BUILTIN_SKIP_SKILLS = {"parry", "raise shield", "spear throw"}


def _parse_granted_skill_line(line: str) -> Optional[tuple[str, int]]:
    """Extract (skill_name, trade_level) from 'Grants Skill: Level 19 Frostflame (Max Level 20)'."""
    m = _GRANTS_SKILL_RE.match(line.strip())
    if not m:
        return None
    cur_lvl = int(m.group(1)) if m.group(1) else 0
    skill_name = re.sub(r"\s*\([^)]*\)\s*$", "", m.group(2)).strip()
    max_lvl = int(m.group(3)) if m.group(3) else 0
    if not skill_name or skill_name.lower() in _BUILTIN_SKIP_SKILLS:
        return None
    # In PoE 2, Trade indexes items by their full/max granted skill level even if scaled down on character
    trade_level = max(cur_lvl, max_lvl)
    return (skill_name, trade_level)


def parse_poe2_clipboard(raw_text: str) -> Optional[ParsedClipboardItem]:
    """Parse PoE 2 item text copied via Ctrl+C or Ctrl+Alt+C in English or Spanish."""
    if not raw_text or ("Rarity:" not in raw_text and "Rareza:" not in raw_text):
        return None

    text = raw_text.replace("\r\n", "\n").strip()
    sections = [
        [
            ln.strip()
            for ln in sec.strip().splitlines()
            if ln.strip() and not (ln.strip().startswith("{") and ln.strip().endswith("}"))
        ]
        for sec in text.split(_SECTION_SEP)
    ]
    sections = [s for s in sections if s]
    if not sections:
        return None

    locale = "es" if "Rareza:" in text else "en"
    item = ParsedClipboardItem(raw_text=text, locale=locale)

    # Section 0: Header
    header = sections[0]
    name_lines: list[str] = []
    for line in header:
        if line.startswith(("Item Class:", "Clase de objeto:")):
            item.item_class = line.split(":", 1)[1].strip()
        elif line.startswith(("Rarity:", "Rareza:")):
            raw_r = line.split(":", 1)[1].strip().lower()
            item.rarity = _RARITY_MAP.get(raw_r, raw_r.title())
        else:
            name_lines.append(line)

    if len(name_lines) >= 2:
        item.name = name_lines[0]
        item.base_type = name_lines[1]
    elif len(name_lines) == 1:
        item.name = name_lines[0]
        item.base_type = name_lines[0]

    # Parse remaining sections
    mod_sections: list[list[str]] = []
    for idx, sec in enumerate(sections[1:], start=1):
        first = sec[0]
        first_low = first.lower()

        if first_low.startswith(("requirements:", "requisitos:")):
            continue
        if len(sec) == 1 and first_low in {"corrupted", "corrupto"}:
            item.corrupted = True
            continue
        if len(sec) == 1 and first_low in {"unidentified", "sin identificar"}:
            item.unidentified = True
            continue
        if len(sec) == 1 and first_low in {
            "mirrored",
            "split",
            "sanctified",
            "unmodifiable",
            "not cultivated vaal unique",
            "cultivated vaal unique",
        }:
            continue
        if first_low.startswith(("item level:", "nivel de objeto:")):
            m = _NUM_RE.search(first)
            if m:
                item.item_level = int(float(m.group(0)))
            continue
        if first_low.startswith(("sockets:", "engarces:")):
            sock_str = first.split(":", 1)[1].strip()
            # PoE 2 rune sockets appear as e.g. "S S S" (or "S S")
            tokens = re.findall(r"[SRGBWA]", sock_str.upper())
            item.sockets = len(tokens) if tokens else len(sock_str.split())
            continue
        if first_low.startswith(("note:", "nota:", "place into", "coloca esto", "right click", "clic derecho")):
            continue

        # Detect Ritual Tribute cost line (e.g. "Tribute: 3,450" or "Cost: 2,800 Tribute" or "Tributo: 3,450")
        tribute_found = False
        for line in sec:
            m_trib = re.search(r"(?:tribute|tributo|cost|costo)\s*:?\s*([\d,.\s]+)", line, flags=re.I)
            if m_trib and ("tribute" in line.lower() or "tributo" in line.lower()):
                digits = re.sub(r"[^\d]", "", m_trib.group(1))
                if digits:
                    item.tribute_cost = int(digits)
                    tribute_found = True
        if tribute_found and len(sec) <= 2:
            continue

        # Properties section (handles "(augmented)" / "(unmet)" annotations cleanly)
        is_prop_section = False
        non_prop_lines: list[str] = []
        for line in sec:
            llow = line.lower()
            gs = _parse_granted_skill_line(line)
            if gs is not None:
                item.granted_skills.append(gs)
                continue
            if llow.startswith(("stack size:", "tamaño de pila:", "tamano de pila:")):
                m = re.search(r":\s*([\d,.]+)", line)
                if m:
                    item.stack_size = int(re.sub(r"[^\d]", "", m.group(1)) or "1")
                is_prop_section = True
            elif llow.startswith(("quality:", "calidad:")):
                m = _NUM_RE.search(line)
                if m:
                    item.quality = int(float(m.group(0)))
                is_prop_section = True
            elif ":" in line and not _MOD_TAG_SUFFIX_RE.search(line):
                key, val = line.split(":", 1)
                canon = _PROP_KEY_MAP.get(key.strip().lower())
                if canon:
                    clean_val = re.sub(r"\s*\((?:augmented|unmet|aumentado)\)\s*", "", val, flags=re.I).strip()
                    item.properties[canon] = clean_val
                    is_prop_section = True
                else:
                    non_prop_lines.append(line)
            else:
                non_prop_lines.append(line)

        if not non_prop_lines:
            continue
        sec_to_classify = non_prop_lines

        # Skip flavour text on Uniques (always last section with no numbers and not tagged mods)
        if (
            item.rarity == "Unique"
            and idx == len(sections) - 1
            and not any(_NUM_RE.search(l) for l in sec_to_classify)
            and not any(_MOD_TAG_SUFFIX_RE.search(l) for l in sec_to_classify)
        ):
            continue

        remaining = sec_to_classify

        if all(any(t in l.lower() for t in ("(rune)", "(runa)")) for l in remaining):
            item.rune_mods.extend(remaining)
        elif all(any(t in l.lower() for t in ("(enchant)", "(encantamiento)")) for l in remaining):
            item.enchant_mods.extend(remaining)
        elif all(any(t in l.lower() for t in ("(implicit)", "(implícito)", "(implicito)")) for l in remaining):
            item.implicit_mods.extend(remaining)
        elif all(any(t in l.lower() for t in ("(fractured)", "(fracturado)")) for l in remaining):
            item.fractured_mods.extend(remaining)
        elif all(any(t in l.lower() for t in ("(desecrated)", "(profanado)")) for l in remaining):
            item.desecrated_mods.extend(remaining)
        else:
            mod_sections.append(remaining)

    if mod_sections:
        for block in mod_sections:
            for line in block:
                llow = line.lower()
                if "(implicit)" in llow or "(implícito)" in llow or "(implicito)" in llow:
                    item.implicit_mods.append(line)
                elif "(rune)" in llow or "(runa)" in llow:
                    item.rune_mods.append(line)
                elif "(enchant)" in llow or "(encantamiento)" in llow:
                    item.enchant_mods.append(line)
                elif "(fractured)" in llow or "(fracturado)" in llow:
                    item.fractured_mods.append(line)
                elif "(desecrated)" in llow or "(profanado)" in llow:
                    item.desecrated_mods.append(line)
                else:
                    item.explicit_mods.append(line)

    return item


def _extract_total_weapon_dps(item: ParsedClipboardItem) -> float:
    aps_str = item.properties.get("Attacks per Second", "")
    aps_m = _NUM_RE.search(aps_str)
    if not aps_m:
        return 0.0
    aps = float(aps_m.group(0))
    total_avg = 0.0
    for key in ("Physical Damage", "Elemental Damage", "Chaos Damage"):
        raw = item.properties.get(key, "")
        for lo, hi in re.findall(r"(\d+)\s*-\s*(\d+)", raw):
            total_avg += (float(lo) + float(hi)) * 0.5
    return total_avg * aps


def _evaluate_rare_item(item: ParsedClipboardItem, ex_per_div: float) -> tuple[float, str, str, list[str]]:
    """Heuristic PoE 2 Rare/Magic gear valuation (English & Spanish mods)."""
    score = 0.0
    notes: list[str] = []
    all_mods = (
        item.implicit_mods
        + item.explicit_mods
        + item.desecrated_mods
        + item.fractured_mods
        + item.enchant_mods
    )

    total_res = 0.0
    chaos_res = 0.0
    life = 0.0
    move_speed = 0.0
    spirit = 0.0
    rarity_find = 0.0
    all_attr = 0.0

    for mod in all_mods:
        low = mod.lower()

        # +N to Level of all ... Skills (EN + ES)
        m_skill = re.search(
            r"\+(\d+)\s+(?:to level of all .*skills|al nivel de todas las habilidades)",
            low,
        )
        if m_skill:
            lvl = int(m_skill.group(1))
            score += lvl * 2.2
            notes.append(f"+{lvl} Skills")
            continue

        # Movement Speed (EN + ES)
        m_ms = re.search(
            r"(\d+)%\s+(?:increased movement speed|de velocidad de movimiento aumentada)",
            low,
        )
        if m_ms:
            ms = float(m_ms.group(1))
            move_speed = max(move_speed, ms)
            if ms >= 35:
                score += 4.5
                notes.append(f"{int(ms)}% Move Speed (T1)")
            elif ms >= 30:
                score += 3.0
                notes.append(f"{int(ms)}% Move Speed")
            elif ms >= 25:
                score += 1.5
                notes.append(f"{int(ms)}% Move Speed")

        # Maximum Life (EN + ES)
        m_life = re.search(r"\+(\d+)\s+(?:to maximum life|a la vida máxima|a la vida maxima)", low)
        if m_life:
            val = float(m_life.group(1))
            life += val
            if val >= 100:
                score += 2.2
                notes.append(f"+{int(val)} Life")
            elif val >= 70:
                score += 1.2
                notes.append(f"+{int(val)} Life")

        # Spirit (EN + ES)
        m_sp = re.search(r"\+(\d+)\s+(?:to spirit|al espíritu|al espiritu)", low)
        if m_sp:
            val = float(m_sp.group(1))
            spirit += val
            if val >= 40:
                score += 2.5
                notes.append(f"+{int(val)} Spirit")
            elif val >= 25:
                score += 1.2
                notes.append(f"+{int(val)} Spirit")

        # Increased Rarity (EN + ES)
        m_rar = re.search(
            r"(\d+)%\s+(?:increased rarity of items found|de rareza de los objetos encontrados aumentada|más de rareza de objetos)",
            low,
        )
        if m_rar:
            val = float(m_rar.group(1))
            rarity_find += val
            if val >= 30:
                score += 2.5
                notes.append(f"+{int(val)}% Rarity")
            elif val >= 18:
                score += 1.2
                notes.append(f"+{int(val)}% Rarity")

        # Elemental resistances (EN + ES)
        m_all_res = re.search(
            r"\+(\d+)%\s+(?:to all elemental resistances|a todas las resistencias elementales)",
            low,
        )
        if m_all_res:
            total_res += float(m_all_res.group(1)) * 3.0
        else:
            m_res = re.search(
                r"\+(\d+)%\s+(?:to (?:fire|cold|lightning) resistance|a la resistencia al (?:fuego|frío|frio|rayo))",
                low,
            )
            if m_res:
                total_res += float(m_res.group(1))

        # Chaos resistance (EN + ES)
        m_ch = re.search(r"\+(\d+)%\s+(?:to chaos resistance|a la resistencia al caos)", low)
        if m_ch:
            chaos_res += float(m_ch.group(1))

        # Attributes (EN + ES)
        m_attr = re.search(r"\+(\d+)\s+(?:to all attributes|a todos los atributos)", low)
        if m_attr:
            all_attr += float(m_attr.group(1)) * 3.0
        else:
            m_single = re.search(
                r"\+(\d+)\s+(?:to (?:strength|dexterity|intelligence)|a la (?:fuerza|destreza|inteligencia))",
                low,
            )
            if m_single:
                all_attr += float(m_single.group(1))

        # Cast / Attack speed & Crit (EN + ES)
        if re.search(r"(?:2\d|3\d)%\s+(?:increased (?:cast|attack) speed|de velocidad de (?:ataque|lanzamiento))", low):
            score += 1.5
            notes.append("High Speed")
        if re.search(
            r"(?:3\d|4\d|5\d)%\s+(?:increased critical (?:damage bonus|hit chance)|de (?:daño|probabilidad de impacto) crítico)",
            low,
        ):
            score += 1.4
            notes.append("High Crit")

    if total_res >= 100:
        score += 3.2
        notes.append(f"{int(total_res)}% Ele Res")
    elif total_res >= 70:
        score += 2.0
        notes.append(f"{int(total_res)}% Ele Res")
    elif total_res >= 45:
        score += 0.9

    if chaos_res >= 25:
        score += 2.0
        notes.append(f"+{int(chaos_res)}% Chaos Res")
    elif chaos_res >= 15:
        score += 1.0

    if all_attr >= 60:
        score += 1.6
        notes.append(f"+{int(all_attr)} Attrs")

    es_str = item.properties.get("Energy Shield", "")
    es_m = _NUM_RE.search(es_str)
    if es_m:
        es_val = float(es_m.group(0))
        if es_val >= 550:
            score += 4.0
            notes.append(f"{int(es_val)} ES")
        elif es_val >= 350:
            score += 2.2
            notes.append(f"{int(es_val)} ES")

    dps = _extract_total_weapon_dps(item)
    if dps >= 650:
        score += 5.0
        notes.append(f"{int(dps)} DPS")
    elif dps >= 450:
        score += 3.0
        notes.append(f"{int(dps)} DPS")
    elif dps >= 300:
        score += 1.5
        notes.append(f"{int(dps)} DPS")

    if item.item_level >= 82:
        score += 0.8

    if score >= 9.5:
        est_ex = ex_per_div * 1.5
        return est_ex, "~1–5+ div (Rare Top)", "divine", notes[:4]
    if score >= 6.8:
        return 120.0, "~60–250 ex (Rare Alto)", "high", notes[:4]
    if score >= 4.5:
        return 30.0, "~15–60 ex (Rare Bueno)", "mid", notes[:4]
    if score >= 2.5:
        return 6.0, "~3–15 ex (Rare Medio)", "low", notes[:4]
    return 1.0, "<3 ex (Rare Bajo)", "low", notes[:3]


def _translate_es_name(name: str) -> str:
    return _ES_TO_EN_NAMES.get(name.strip().lower(), name)


def build_trade2_url(item: ParsedClipboardItem, league: str) -> str:
    league_q = urllib.parse.quote(league)
    return f"https://www.pathofexile.com/trade2/search/poe2/{league_q}"


def _unique_feature_tags(item: ParsedClipboardItem) -> list[str]:
    tags: list[str] = []
    for skill_name, lvl in item.granted_skills[:2]:
        tags.append(f"Lv{lvl} {skill_name}" if lvl > 0 else skill_name)
    if item.sockets >= 2:
        tags.append(f"{item.sockets} Sockets")
    if item.corrupted:
        tags.append("Corrupted")
    return tags


def price_clipboard_item(
    raw_text: str,
    catalog: PriceCatalog,
    screen_x: int,
    screen_y: int,
    display_unit: str = "auto",
    trade_client: Optional[PoE2TradeClient] = None,
    use_live_trade: bool = False,
) -> Optional[ClipboardPriceResult]:
    """Parse copied PoE 2 item text (EN/ES) and compute estimated price + live Trade2 lookup for Uniques & Rares."""
    item = parse_poe2_clipboard(raw_text)
    if item is None:
        return None

    lookup_name = _translate_es_name(item.name)
    lookup_base = _translate_es_name(item.base_type)
    trade_url = build_trade2_url(item, catalog.league)

    def _attach_tribute_note(notes_list: list[str], total_ex: Optional[float]) -> Optional[float]:
        if item.tribute_cost and item.tribute_cost > 0 and total_ex is not None:
            ratio = (total_ex / item.tribute_cost) * 1000.0
            notes_list.append(f"{ratio:.1f} ex/1k Tributo ({item.tribute_cost:,})")
            return ratio
        return None

    # 1. Uniques: ALWAYS prefer live official PoE 2 Trade2 (respects Granted Skill Level, Sockets, Corrupted Implicits)
    if item.rarity == "Unique":
        base_entry = catalog.lookup_by_name(
            name=lookup_name,
            base_type=lookup_base,
            corrupted=True if item.corrupted else None,
        )
        base_floor_lbl = ""
        if base_entry is not None:
            base_floor_lbl, _ = format_price(
                base_entry.exalted_value,
                base_entry.divine_value,
                display_unit=display_unit,
            )

        quote = None
        if use_live_trade and trade_client is not None and item.locale == "en":
            quote = trade_client.search_item_prices(item, catalog.league, catalog.rates)
        elif trade_client is not None and item.locale == "en":
            # Even when live queries are disabled, build a pre-filtered Trade2 URL for 1-click browser check
            trade_url = trade_client.build_prefiltered_url(item, catalog.league)

        if quote is not None and quote.search_url:
            trade_url = quote.search_url

        if quote is not None and quote.median_exalted is not None:
            med_ex = quote.median_exalted
            med_div = med_ex / max(1.0, catalog.rates.exalted_per_divine)
            label, tier = format_price(med_ex, med_div, display_unit=display_unit)
            status_txt = "Buyout" if quote.status_option == "securable" else "Online"
            notes = [f"{status_txt} · {quote.total_matches} ofertas"]
            if quote.sample_prices:
                notes.append("Top: " + ", ".join(quote.sample_prices[:4]))
            ratio = _attach_tribute_note(notes, med_ex)
            return ClipboardPriceResult(
                item=item,
                screen_x=screen_x,
                screen_y=screen_y,
                exalted_value=med_ex,
                divine_value=med_div,
                price_label=f"~{label} (Trade2)",
                tier=tier,
                source="PoE 2 Trade Oficial",
                notes=notes,
                filter_tags=quote.applied_filters or _unique_feature_tags(item),
                base_floor_label=base_floor_lbl,
                trade_url=trade_url,
                matched_entry=base_entry,
                trade_quote=quote,
                exalted_per_1k_tribute=ratio,
            )

        # Fallback to poe.ninja floor price, labeled HONESTLY when special rolls/skills exist
        feature_tags = _unique_feature_tags(item)
        if base_entry is not None:
            total_ex = base_entry.exalted_value * max(1, item.stack_size)
            total_div = base_entry.divine_value * max(1, item.stack_size)
            label, tier = format_price(total_ex, total_div, display_unit=display_unit)
            has_special = bool(item.granted_skills or item.sockets >= 2 or item.corrupted)
            notes = []
            if has_special:
                notes.append("Solo precio base (sin skills/rolls) — revisa Trade2")
            if quote is not None and quote.error_reason:
                notes.append(f"Trade2: {quote.error_reason}")
            elif base_entry.listing_count:
                notes.append(f"{base_entry.listing_count} listings base")
            ratio = _attach_tribute_note(notes, total_ex)
            return ClipboardPriceResult(
                item=item,
                screen_x=screen_x,
                screen_y=screen_y,
                exalted_value=total_ex,
                divine_value=total_div,
                price_label=f"{label} (base)" if has_special else label,
                tier=tier,
                source=f"{base_entry.source} (base)" if has_special else base_entry.source,
                notes=notes,
                filter_tags=feature_tags,
                base_floor_label=base_floor_lbl,
                trade_url=trade_url,
                matched_entry=base_entry,
                trade_quote=quote,
                exalted_per_1k_tribute=ratio,
            )

    # 2. Direct market catalog lookup (Currency, Omens, Runes, Fragments, Tablets, Gems)
    if item.rarity in {"Currency", "Gem"} or item.rarity == "Normal" or item.item_class in {
        "Stackable Currency",
        "Objetos monetarios apilables",
        "Omen",
        "Presagio",
        "Socketable",
        "Tablet",
        "Tablilla",
        "Relic",
        "Map Fragments",
        "Uncut Skill Gems",
        "Uncut Support Gems",
        "Uncut Spirit Gems",
    }:
        entry = catalog.lookup_by_name(
            name=lookup_name,
            base_type=lookup_base,
            corrupted=True if item.corrupted else None,
        )
        if entry is not None:
            total_ex = entry.exalted_value * max(1, item.stack_size)
            total_div = entry.divine_value * max(1, item.stack_size)
            label, tier = format_price(total_ex, total_div, display_unit=display_unit)
            notes = []
            if item.stack_size > 1:
                unit_lbl, _ = format_price(entry.exalted_value, entry.divine_value, display_unit=display_unit)
                notes.append(f"×{item.stack_size} ({unit_lbl} c/u)")
            if item.corrupted:
                notes.append("Corrupted")
            if entry.listing_count:
                notes.append(f"{entry.listing_count} listings")
            ratio = _attach_tribute_note(notes, total_ex)
            return ClipboardPriceResult(
                item=item,
                screen_x=screen_x,
                screen_y=screen_y,
                exalted_value=total_ex,
                divine_value=total_div,
                price_label=label,
                tier=tier,
                source=entry.source,
                notes=notes,
                trade_url=trade_url,
                matched_entry=entry,
                exalted_per_1k_tribute=ratio,
            )

    # 3. Rare / Magic: try live official PoE 2 Trade API first (when enabled), fallback to local mod evaluator
    if item.rarity in {"Rare", "Magic"}:
        quote = None
        if use_live_trade and trade_client is not None and item.rarity == "Rare" and item.locale == "en":
            quote = trade_client.search_item_prices(item, catalog.league, catalog.rates)
        elif trade_client is not None and item.rarity == "Rare" and item.locale == "en":
            trade_url = trade_client.build_prefiltered_url(item, catalog.league)

        if quote is not None and quote.search_url:
            trade_url = quote.search_url

        if quote is not None and quote.median_exalted is not None:
            med_ex = quote.median_exalted
            med_div = med_ex / max(1.0, catalog.rates.exalted_per_divine)
            label, tier = format_price(med_ex, med_div, display_unit=display_unit)
            status_txt = "Buyout" if quote.status_option == "securable" else "Online"
            notes = [f"{status_txt} · {quote.total_matches} ofertas"]
            if quote.sample_prices:
                notes.append("Top: " + ", ".join(quote.sample_prices[:4]))
            ratio = _attach_tribute_note(notes, med_ex)
            return ClipboardPriceResult(
                item=item,
                screen_x=screen_x,
                screen_y=screen_y,
                exalted_value=med_ex,
                divine_value=med_div,
                price_label=f"~{label} (Trade2)",
                tier=tier,
                source="PoE 2 Trade Oficial",
                notes=notes,
                filter_tags=quote.applied_filters,
                trade_url=trade_url,
                trade_quote=quote,
                exalted_per_1k_tribute=ratio,
            )

        est_ex, label, tier, notes = _evaluate_rare_item(item, catalog.rates.exalted_per_divine)
        est_div = est_ex / max(1.0, catalog.rates.exalted_per_divine)
        if item.corrupted:
            notes.append("Corrupted")
        if quote is not None and quote.error_reason:
            notes.append(f"Trade2: {quote.error_reason}")
        ratio = _attach_tribute_note(notes, est_ex)
        return ClipboardPriceResult(
            item=item,
            screen_x=screen_x,
            screen_y=screen_y,
            exalted_value=est_ex,
            divine_value=est_div,
            price_label=label,
            tier=tier,
            source="Estimador de Mods PoE2",
            notes=notes,
            filter_tags=quote.applied_filters if quote is not None else [],
            trade_url=trade_url,
            trade_quote=quote,
            exalted_per_1k_tribute=ratio,
        )

    # 4. Fallback by base_type
    entry = catalog.lookup_by_name(name=lookup_name, base_type=lookup_base)
    if entry is not None:
        total_ex = entry.exalted_value * max(1, item.stack_size)
        total_div = entry.divine_value * max(1, item.stack_size)
        label, tier = format_price(total_ex, total_div, display_unit=display_unit)
        notes = [f"Base: {item.base_type}"] if item.base_type else []
        ratio = _attach_tribute_note(notes, total_ex)
        return ClipboardPriceResult(
            item=item,
            screen_x=screen_x,
            screen_y=screen_y,
            exalted_value=total_ex,
            divine_value=total_div,
            price_label=label,
            tier=tier,
            source=entry.source,
            notes=notes,
            trade_url=trade_url,
            matched_entry=entry,
            exalted_per_1k_tribute=ratio,
        )

    return ClipboardPriceResult(
        item=item,
        screen_x=screen_x,
        screen_y=screen_y,
        price_label="Sin precio en catálogo",
        tier="low",
        source=catalog.rates.source,
        notes=[f"ilvl {item.item_level}"] if item.item_level else [],
        trade_url=trade_url,
    )
