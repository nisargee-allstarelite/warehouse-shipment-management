"""
Bucketing logic - groups seller notes into broad product categories.

Three kinds of notes, based on what info is present:
  - SKU only (e.g. "WTSN026-DNMSHT-07-LT WASH-M"): the category code
    (2nd dash segment, or 2nd+3rd combined for codes like SWEAT-JKT) is
    looked up in CATEGORY_MAP. Unmapped codes go into "Others".
  - Descriptive name only (e.g. "WATSON BONES SNEAKERS (COLOR) - Size L"):
    matched against our known category names (88 finalized categories:
    shoe lines, named apparel, generic categories, accessories) so e.g.
    "JORDAN BASKETBALL JERSEY" routes into the shared "Basketball Jersey"
    bucket rather than creating a one-off bucket for the literal name.
    Anything that looks like a real product but doesn't match a known
    category lands in "Others". Genuinely unparseable fragments (too
    short, a bare number, a stray size/qty leftover) go to NEEDS REVIEW.
  - Both name and SKU: "PRODUCT NAME (COLOR) - Size L - SKU: XXXXX".
    Bucketed by the descriptive name (broad category), SKU kept as a
    field for reference/lookup.

CATEGORY_MAP was expanded by cross-referencing the full Shopify product
catalog: for every SKU, the product's title was classified using the same
match_known_category_name() logic used for descriptive notes, then every
SKU code was checked for how consistently it corresponded to one category.
Codes that were reliably (>=90%) one category were added directly; codes
that meant different things depending on context were resolved by hand
(see match_category_code()'s SKELETOR handling for the one code that
genuinely needs to know the SKU's total segment count, not just its
content). Several OLD entries also had their VALUE updated, not just kept
as-is - some legacy category names (e.g. "Denim Shorts", "Cotton Shorts",
"Tapestry Shorts") don't correspond to any of the current 88 categories,
so those were mapped to the real current bucket name instead.

Every order produces exactly ONE row in exactly ONE bucket, no matter how
many line items its note contains:
  - More than one unit (2+ lines, or a qty > 1), even if every item is
    the same product -> one row in Bundles, with a compact "N items"
    summary that expands to full detail on click
  - A single unit -> one simple row in its product bucket
This matters beyond display - the "Ship all in this bucket" button
collects every order_id shown and ships each one once. A duplicated
order_id across two rows would mean two real label purchases for one
order, so one-row-per-order is enforced here, not just cosmetic.
"""

import re

OTHERS = "Others"
NEEDS_REVIEW = "\u26a0\ufe0f NEEDS REVIEW"
BUNDLES = "\U0001F4E6 BUNDLES (multi-item orders)"

# ─── SKU code lookup (expanded from the full product catalog) ─────────
#
# Every code below was checked against real product titles across the
# whole catalog and confirmed to correspond to one category at least 90%
# of the time (most are 95-100%). A handful of codes that genuinely meant
# different things in different contexts were resolved by hand rather
# than guessed - those decisions are baked into the values below.
CATEGORY_MAP = {
    # --- Shoe lines ---
    "ARCTIC FOX":   "Artic Fox",
    "BCK":          "Backpack",
    "BB":           "Boneba",
    "BONES":        "Bones",
    "BON":          "Bones",
    "BRANDX":       "Bones",
    "BS":           "Bonesta",
    "BONESTA":      "Bonesta",
    "CB":           "Chunky Bones",
    "CHUNKY BONES": "Chunky Bones",
    "CM":           "Cosmos",
    "COURT":        "Court Classic",
    "CRYPT KEPPER": "Crypt Crawler",
    "IV":           "Invader",
    "K FLIP":       "K Flip",
    "KFC":          "K Flip",
    "KFJ":          "K Flip",
    "K":            "K Flip",
    "KF":           "K Flip",
    "L1":           "Lifestyle 01",
    "LP":           "LoPro/LoPros",
    "LR":           "Lyte Runner",
    "NORTH":        "North Star",
    "RAIDER":       "Raider",
    "ROCKSTAR":     "Rockstar",
    "SOUL":         "Soul Sprinter",
    "TRAILMAX":     "Trailmax",
    "RACR":         "Triple 7 Racer",
    "VC":           "Vulcan/Vulcans",
    "VULCAN":       "Vulcan/Vulcans",
    "HVC":          "Vulcan/Vulcans",
    "VC2":          "Vulcan/Vulcans",
    "VT":           "Vulture",
    "VULTURE":      "Vulture",
    "VV2":          "Vulture V2",
    "CC":           "Concord",
    "A":            "Anuras",
    "7SVN7":        "7SVN7",
    # SKELETOR is intentionally NOT listed here - it means a different shoe
    # depending on the SKU's total length, handled by match_category_code()
    # before this dict is ever consulted. See that function for details.

    # --- Named apparel ---
    "BBPAC":  "Baseball Jersey",
    "YPOJ":   "Baseball Jersey",
    "BAJ":    "Baseball Jersey",
    "YBAJ":   "Baseball Jersey",
    "BJ":     "Baseball Jersey",
    "YBBJ":   "Basketball Jersey",
    "YBBL":   "Basketball Jersey",
    "YYBBJ":  "Basketball Jersey",
    "BBJ":    "Basketball Jersey",
    "BBS":    "Basketball Shorts",
    "DJKT":   "Denim Jacket",
    "SFLNL":  "Flannel Shirt",
    "FLNL":   "Flannel Shirt",
    "FBJ":    "Football Jersey",
    "YFBJ":   "Football Jersey",
    "CFBJ":   "Football Jersey",
    "YYFBJ":  "Football Jersey",
    "HKY":    "Hockey Jersey",
    "HKYJ":   "Hockey Jersey",
    "YHKYJ":  "Hockey Jersey",
    "YHKY":   "Hockey Jersey",
    "YYHKYJ": "Hockey Jersey",
    "JDRESS": "Jersey Dress",
    "JD":     "Jersey Dress",
    "JDRS":   "Jersey Dress",
    "BJD":    "Jersey Dress",
    "LJKT":   "Leather Jacket",
    "LSHT":   "Long Sleeve Tee",
    "MOTO":   "Moto Jacket",
    "YRJKT":  "Moto Jacket",
    "PUFF":   "Puffer Jacket/Vest",
    "RJKT":   "Racing Jackets",
    "WMJKT":  "Racing Jackets",
    "YWMJKT": "Racing Jackets",
    "RCKT":   "Rock Tshirt",
    "SJKT":   "Satin Jacket",
    "YYSJKT": "Satin Jacket",
    "PJKT":   "Satin Jacket",
    "SATIN":  "Satin Jacket",
    "YJKT":   "Satin Jacket",
    "YPJKT":  "Satin Jacket",
    "YSJKT":  "Satin Jacket",
    "SPAN":   "Satin Pants",
    "RSWP":   "Satin Pants",
    "SHRP":   "Sherpa Jacket",
    "SOCC":   "Soccer Jersey",
    "YSOCC":  "Soccer Jersey",
    "SOC":    "Soccer Jersey",
    "BSWEAT":  "Sweatsuit",
    "YHSWEAT": "Sweatsuit",
    "YBSWEAT": "Sweatsuit",
    "HSWEAT":  "Sweatsuit",
    "VJKT":   "Varsity Jacket",
    "VJKY":   "Varsity Jacket",
    "WVJKT":  "Varsity Jacket",
    "YVJKT":  "Varsity Jacket",
    "YVJKY":  "Varsity Jacket",
    "WJKT":   "Work Jacket",
    "WORK":   "Work Jacket",
    "WKJKT":  "Work Jacket",
    "WSHT":   "Work Shirt",
    "DNMWSHT": "Work Shirt",
    "SHRT":   "Work Shirt",

    # --- Generic categories ---
    "CROP":     "Crop Top",
    "DNM":      "Denim",
    "JEAN":     "Denim",
    "BX":       "Denim",
    "WTSN":     "Denim",
    "DSSHT":    "Denim",
    "QZIPSHT":  "Denim",
    "MINK":     "Jackets",
    "WKKT":     "Jackets",
    "YWKJKT":   "Jackets",
    "POJ":      "Jerseys",
    "CARGO":    "Pants",
    "PPNTS":    "Pants",
    "UATW":     "Pants",
    "3337N":    "Pants",
    "LPOLO":    "Polo",
    "POLO":     "Polo",
    "PWSHT":    "Shirt",
    "SPOLO":    "Shirt",
    "WSILK":    "Shirt",
    "LBTN":     "Shirt",
    "DNMSHT":   "Shorts",
    "CSHT":     "Shorts",
    "CARPSHT":  "Shorts",
    "LESHT":    "Shorts",
    "CRODNMSHT": "Shorts",
    "KSHT":     "Shorts",
    "SSHT":     "Shorts",
    "SHT":      "Shorts",
    "YSHT":     "Shorts",
    "MSHT":     "Shorts",
    "RC":       "Sneakers",
    "OT":       "Sneakers",
    "S":        "Sneakers",
    "M":        "Sneakers",
    "SK8":      "Sneakers",
    "SS":       "Sneakers",
    "CSWT":     "Sweater",
    "SWT":      "Sweater",
    "SWEAT":    "Sweatpants",
    "FSWEAT":   "Sweatpants",
    "CUTSHT":   "Tshirts",
    "TFLNL":    "Tshirts",
    "SLTSHT":   "Tshirts",
    "BARBIE":   "Tshirts",
    "ETSHT":    "Tshirts",
    "MTSHT":    "Tshirts",
    "TSHT":     "Tshirts",
    "DTG":      "Tshirts",
    "YTSHT":    "Tshirts",
    "THST":     "Tshirts",
    "LTSHT":    "Tshirts",
    "HTSHT":    "Tshirts",
    "VEST":     "Vest",

    # --- Accessories ---
    "CHAIN":  "Denim Chain",
    "DUFF":   "Duffle Bag",
    "FHAT":   "Hats",
    "TRUCK":  "Hats",
    "DAD":    "Hats",
    "BUCK":   "Hats",
    "CHAT":   "Hats",
    "THAT":   "Hats",
    "YCHAT":  "Hats",
    "YTRUCK": "Hats",
    "YTHAT":  "Hats",
    "CORD":   "Hats",
    "BKT":    "Hats",
    "YHAT":   "Hats",
    "LN":     "Lanyard",
    "PIN":    "Pin",
    "RUG":    "Rug",
    "SNAP":   "Snapback",
    "HAT":    "Snapback",
    "SOCK":   "Socks",
    "SCK":    "Socks",
    "BEAN":   "Beanie",
    "BEANIE": "Beanie",
    "CAP":    "Beanie",
    "BHAT":   "Beanie",
    "BOX":    "Boxers",

    # --- Two-segment compound codes (checked as parts[1]-parts[2] first,
    # e.g. "SWEAT-JKT" or "TRUMP-TSHT" - see match_category_code below) ---
    "SWEAT-JKT":  "Jackets",
    "TAPE-SHT":   "Shorts",
    "SWEAT-PNT":  "Sweatpants",
    "TRUMP-SHOE": "Sneakers",
    "TRUMP-TSHT": "Tshirts",
    "TRUMP-HOOD": "Hoodie",
    "DTG-SB25":   "Tshirts",

    # --- Codes that needed a manual call rather than a clean data majority ---
    "TAPE":   "Hoodie",
    "HOOD":   "Hoodie",
    "YHOOD":  "Hoodie",
}


def match_category_code(parts):
    """Try a combined 2-segment code first (e.g. SWEAT-JKT), then a plain
    single-segment code (e.g. BBJ). Returns the friendly category name.

    SKELETOR is a special case handled before anything else: the SAME code
    means a genuinely different shoe depending on the SKU's total length
    (e.g. BRANDX-SKELETOR-01-5 has 4 segments -> "Skeletor", while a
    5-segment SKELETOR SKU -> "Skeletor 2") - confirmed against real
    catalog data with zero exceptions either way, so this is a reliable
    rule, not a guess.
    """
    if len(parts) >= 2 and parts[1].strip().upper() == "SKELETOR":
        return "Skeletor" if len(parts) == 4 else "Skeletor 2"

    if len(parts) >= 3:
        two_seg = f"{parts[1]}-{parts[2]}".strip().upper()
        if two_seg in CATEGORY_MAP:
            return CATEGORY_MAP[two_seg]
    one_seg = parts[1].strip().upper()
    return CATEGORY_MAP.get(one_seg, OTHERS)


# ─── Descriptive-name category matching (88-category master list) ────
#
# Built from product_categories_FINAL.xlsx. Checked in TIERS, not one
# flat pool - a shoe line name (e.g. "BONES", 5 letters) is often
# SHORTER than the generic word that follows it in the same note
# ("SNEAKERS", 8 letters). Pure longest-match-wins across all 88 at once
# would let "Sneakers" win over "Bones" - wrong. So each tier is checked
# in priority order, and only the longest match WITHIN that tier is
# used, before falling through to the next tier. Singular and plural
# forms are both listed explicitly per category for clarity, even where
# substring matching would technically catch the plural via the
# singular form alone.

SHOE_LINE_ALIASES = {
    "COURT CLASSIC 2":  "Court Classic 2",
    "COURT CLASSIC":    "Court Classic",
    "CHUNKY BONES":     "Chunky Bones",
    "CRYPT CRAWLER":    "Crypt Crawler",
    "VULTURE STRAP":    "Vulture Strap",
    "VULTURE V2":       "Vulture V2",
    "VULTURE":          "Vulture",
    "TRIPLE 7 RACER":   "Triple 7 Racer",
    "LIFESTYLE 01":     "Lifestyle 01",
    "SOUL SPRINTER":    "Soul Sprinter",
    "LYTE RUNNER":      "Lyte Runner",
    "NORTH STAR":       "North Star",
    "ARTIC FOX":        "Artic Fox",
    "ARCTIC FOX":       "Artic Fox",
    "K FLIP":           "K Flip",
    "K-FLIP":           "K Flip",
    "KFLIP":            "K Flip",
    "BONESTA":          "Bonesta",
    "BONEBA":           "Boneba",
    "BONES":            "Bones",
    "VULCAN/VULCANS":   "Vulcan/Vulcans",
    "VULCANS":          "Vulcan/Vulcans",
    "VULCAN":           "Vulcan/Vulcans",
    "INVADER":          "Invader",
    "ROCKSTAR":         "Rockstar",
    "SKELETOR 2":       "Skeletor 2",
    "SKELETOR":         "Skeletor",
    "TRAILMAX":         "Trailmax",
    "COSMOS":           "Cosmos",
    "RAIDER":           "Raider",
    "LOPRO/LOPROS":     "LoPro/LoPros",
    "LOPROS":           "LoPro/LoPros",
    "LOPRO":            "LoPro/LoPros",
    "CONCORD":          "Concord",
    "ANURAS":           "Anuras",
    "ANURA":            "Anuras",
    "7SVN7":            "7SVN7",
    "CYBER":            "Cyber",
}

APPAREL_ALIASES = {
    "BASKETBALL JERSEYS": "Basketball Jersey",
    "BASKETBALL JERSEY":  "Basketball Jersey",
    "BASEBALL JERSEYS":   "Baseball Jersey",
    "BASEBALL JERSEY":    "Baseball Jersey",
    "FOOTBALL JERSEYS":   "Football Jersey",
    "FOOTBALL JERSEY":    "Football Jersey",
    "HOCKEY JERSEYS":     "Hockey Jersey",
    "HOCKEY JERSEY":      "Hockey Jersey",
    "SOCCER JERSEYS":     "Soccer Jersey",
    "SOCCER JERSEY":      "Soccer Jersey",
    "MOVIE JERSEYS":      "Movie Jersey",
    "MOVIE JERSEY":       "Movie Jersey",
    "JERSEY DRESSES":     "Jersey Dress",
    "JERSEY DRESS":       "Jersey Dress",
    "BASKETBALL SHORTS":  "Basketball Shorts",
    "BASKETBALL SHORT":   "Basketball Shorts",
    "SATIN JACKETS":      "Satin Jacket",
    "SATIN JACKET":       "Satin Jacket",
    "VARSITY JACKETS":    "Varsity Jacket",
    "VARSITY JACKET":     "Varsity Jacket",
    "MOTO JACKETS":       "Moto Jacket",
    "MOTO JACKET":        "Moto Jacket",
    "RACING JACKETS":     "Racing Jackets",
    "RACING JACKET":      "Racing Jackets",
    "MINK JACKETS":       "Mink Jacket",
    "MINK JACKET":        "Mink Jacket",
    "DICKIES JACKETS":    "Dickies Jacket",
    "DICKIES JACKET":     "Dickies Jacket",
    "LEATHER JACKETS":    "Leather Jacket",
    "LEATHER JACKET":     "Leather Jacket",
    "SHERPA JACKETS":     "Sherpa Jacket",
    "SHERPA JACKET":      "Sherpa Jacket",
    "PUFFER JACKETS":     "Puffer Jacket/Vest",
    "PUFFER JACKET":      "Puffer Jacket/Vest",
    "PUFFER VESTS":       "Puffer Jacket/Vest",
    "PUFFER VEST":        "Puffer Jacket/Vest",
    "DENIM JACKETS":      "Denim Jacket",
    "DENIM JACKET":       "Denim Jacket",
    "WORK JACKETS":       "Work Jacket",
    "WORK JACKET":        "Work Jacket",
    "FLANNEL SHIRTS":     "Flannel Shirt",
    "FLANNEL SHIRT":      "Flannel Shirt",
    "WORK SHIRTS":        "Work Shirt",
    "WORK SHIRT":         "Work Shirt",
    "SATIN PANTS":        "Satin Pants",
    "SATIN PANT":         "Satin Pants",
    "LONG SLEEVE TEES":   "Long Sleeve Tee",
    "LONG SLEEVE TEE":    "Long Sleeve Tee",
    "LONG SLEEVE TSHIRT": "Long Sleeve Tee",
    "SWEATSUITS":         "Sweatsuit",
    "SWEATSUIT":          "Sweatsuit",
}

ACCESSORY_ALIASES = {
    "PANT CHAINS":  "Denim Chain",
    "PANT CHAIN":   "Denim Chain",
    "DENIM CHAINS": "Denim Chain",
    "DENIM CHAIN":  "Denim Chain",
    "SNAPBACKS":    "Snapback",
    "SNAPBACK":     "Snapback",
    "STRAPBACKS":   "Snapback",
    "STRAPBACK":    "Snapback",
    "BACKPACKS":    "Backpack",
    "BACKPACK":     "Backpack",
    "BOOKBAGS":     "Backpack",
    "BOOKBAG":      "Backpack",
    "DUFFLE BAGS":  "Duffle Bag",
    "DUFFLE BAG":   "Duffle Bag",
    "DUFFLE":       "Duffle Bag",
    "LANYARDS":     "Lanyard",
    "LANYARD":      "Lanyard",
    "BEANIES":      "Beanie",
    "BEANIE":       "Beanie",
    "SOCKS":        "Socks",
    "SOCK":         "Socks",
    "PINS":         "Pin",
    "PIN":          "Pin",
    "RUGS":         "Rug",
    "RUG":          "Rug",
    "BELTS":        "Belts",
    "BELT":         "Belts",
    "FLAGS":        "Flag",
    "FLAG":         "Flag",
    "TRUCKER HAT":  "Hats",
    "DAD HAT":      "Hats",
    "DADHAT":       "Hats",
    "HATS":         "Hats",
    "HAT":          "Hats",
}

GENERIC_ALIASES = {
    "T-SHIRTS":   "Tshirts",
    "T-SHIRT":    "Tshirts",
    "TSHIRTS":    "Tshirts",
    "TSHIRT":     "Tshirts",
    "HOODIES":    "Hoodie",
    "HOODIE":     "Hoodie",
    "SWEATPANTS": "Sweatpants",
    "SWEATSHIRTS": "Sweatshirt",
    "SWEATSHIRT": "Sweatshirt",
    "SWEATERS":   "Sweater",
    "SWEATER":    "Sweater",
    "CROP TOPS":  "Crop Top",
    "CROP TOP":   "Crop Top",
    "POLOS":      "Polo",
    "POLO":       "Polo",
    "VESTS":      "Vest",
    "VEST":       "Vest",
    "SKIRTS":     "Skirt",
    "SKIRT":      "Skirt",
    "UNDERWEAR":  "Underwear",
    "BOXERS":     "Boxers",
    "BOXER":      "Boxers",
    "DENIM":      "Denim",
    "SHORTS":     "Shorts",
    "SHORT":      "Shorts",
    "PANTS":      "Pants",
    "PANT":       "Pants",
    "JERSEYS":    "Jerseys",
    "JERSEY":     "Jerseys",
    "SNEAKERS":   "Sneakers",
    "SNEAKER":    "Sneakers",
    "OUTERWEAR":  "Outerwear",
    "JACKETS":    "Jackets",
    "JACKET":     "Jackets",
    "SHIRTS":     "Shirt",
    "SHIRT":      "Shirt",
}

# Rock band names -> "Rock Tshirt" whenever the note also says TSHIRT.
# (These don't fit a simple substring-of-category-name rule since the
# category name "Rock Tshirt" itself never literally appears in a note.)
ROCK_BANDS = {
    "ACDC", "AC/DC", "AEROSMITH", "DEF LEPPARD", "KISS",
    "MOTLEY CRUE", "M\u00d6TLEY CR\u00dcE", "MOTLEY CR\u00dcE", "M\u00d6TLEY CRUE",
}


def match_known_category_name(name):
    """
    If a plain-text product name contains one of our known category names
    as a phrase (e.g. "JORDAN BASEBALL JERSEY" contains "BASEBALL JERSEY"),
    route it into that shared category bucket instead of creating a one-off
    bucket for the literal name.

    Checked tier by tier (shoe lines -> apparel -> accessories -> generic),
    with longest-match-wins WITHIN each tier - so "Court Classic 2" beats
    "Court Classic", but a shoe line like "Bones" still correctly beats the
    generic word "Sneakers" that usually follows it in the same note, since
    shoe lines are checked as a whole tier before generic words are even
    considered. Falls back to Rock Tshirt / Donation special cases, then
    None if nothing matches at all.
    """
    name_upper = name.upper()

    # Shoe lines and apparel first - both are "specific" tiers.
    for tier in (SHOE_LINE_ALIASES, APPAREL_ALIASES):
        best_match = None
        for alias in tier:
            if alias in name_upper:
                if best_match is None or len(alias) > len(best_match):
                    best_match = alias
        if best_match:
            return tier[best_match]

    # Rock Tshirt: band name + "TSHIRT" together. Checked at the same
    # priority as apparel (Rock Tshirt IS a Named Apparel category) -
    # must run BEFORE the generic tier below, otherwise generic "TSHIRT"
    # matches first and this check never gets a chance to run.
    if "TSHIRT" in name_upper or "T-SHIRT" in name_upper:
        for band in ROCK_BANDS:
            if band in name_upper:
                return "Rock Tshirt"

    # Accessories, then generic categories.
    for tier in (ACCESSORY_ALIASES, GENERIC_ALIASES):
        best_match = None
        for alias in tier:
            if alias in name_upper:
                if best_match is None or len(alias) > len(best_match):
                    best_match = alias
        if best_match:
            return tier[best_match]

    # Donation / charity items
    if "DONATION" in name_upper or "CHARITY" in name_upper:
        return "Donation"

    return None



# ─── Broad bucket groups (what the dashboard actually shows) ──────────
#
# The 86 fine-grained categories above are still computed for every line
# (Sales Insights / analytics read them directly via parse_note_lines), but
# the fulfillment dashboard groups them into a handful of broad buckets so
# the warehouse pulls e.g. ALL shoes in one pass instead of one bucket per
# shoe line. Watson items get their own parallel set of groups
# ("Watson - Shoes", "Watson - Jackets", ...) so Watson stock can be pulled
# separately. The fine category is still kept on every item ("category")
# for the packing slip / Excel export.
#
# Group names deliberately avoid "&" and quotes - bucket keys are dropped
# straight into onclick="..." attributes in the frontend.

GROUP_SHOES = "Shoes"
GROUP_JERSEYS = "Jerseys"
GROUP_JACKETS = "Jackets + Outerwear"
GROUP_TSHIRTS = "T-Shirts"
GROUP_SHIRTS = "Shirts + Polos"
GROUP_HOODIES = "Hoodies + Sweats"
GROUP_SHORTS = "Shorts"
GROUP_PANTS = "Pants + Denim"
GROUP_ACCESSORIES = "Accessories"
WATSON_PREFIX = "Watson – "

_SHOE_CATEGORIES = set(SHOE_LINE_ALIASES.values()) | {"Sneakers"}

CATEGORY_GROUPS = {
    # Jerseys
    "Basketball Jersey": GROUP_JERSEYS, "Baseball Jersey": GROUP_JERSEYS,
    "Football Jersey": GROUP_JERSEYS, "Hockey Jersey": GROUP_JERSEYS,
    "Soccer Jersey": GROUP_JERSEYS, "Movie Jersey": GROUP_JERSEYS,
    "Jersey Dress": GROUP_JERSEYS, "Jerseys": GROUP_JERSEYS,
    # Jackets / outerwear
    "Satin Jacket": GROUP_JACKETS, "Varsity Jacket": GROUP_JACKETS,
    "Moto Jacket": GROUP_JACKETS, "Racing Jackets": GROUP_JACKETS,
    "Mink Jacket": GROUP_JACKETS, "Dickies Jacket": GROUP_JACKETS,
    "Leather Jacket": GROUP_JACKETS, "Sherpa Jacket": GROUP_JACKETS,
    "Puffer Jacket/Vest": GROUP_JACKETS, "Denim Jacket": GROUP_JACKETS,
    "Work Jacket": GROUP_JACKETS, "Jackets": GROUP_JACKETS,
    "Outerwear": GROUP_JACKETS, "Vest": GROUP_JACKETS,
    # T-shirts
    "Tshirts": GROUP_TSHIRTS, "Rock Tshirt": GROUP_TSHIRTS,
    "Long Sleeve Tee": GROUP_TSHIRTS, "Crop Top": GROUP_TSHIRTS,
    # Shirts
    "Shirt": GROUP_SHIRTS, "Flannel Shirt": GROUP_SHIRTS,
    "Work Shirt": GROUP_SHIRTS, "Polo": GROUP_SHIRTS,
    # Hoodies / sweats
    "Hoodie": GROUP_HOODIES, "Sweatshirt": GROUP_HOODIES,
    "Sweater": GROUP_HOODIES, "Sweatpants": GROUP_HOODIES,
    "Sweatsuit": GROUP_HOODIES,
    # Shorts
    "Shorts": GROUP_SHORTS, "Basketball Shorts": GROUP_SHORTS,
    # Pants / denim
    "Pants": GROUP_PANTS, "Satin Pants": GROUP_PANTS,
    "Denim": GROUP_PANTS, "Skirt": GROUP_PANTS,
    # Accessories
    "Backpack": GROUP_ACCESSORIES, "Beanie": GROUP_ACCESSORIES,
    "Belts": GROUP_ACCESSORIES, "Denim Chain": GROUP_ACCESSORIES,
    "Duffle Bag": GROUP_ACCESSORIES, "Flag": GROUP_ACCESSORIES,
    "Hats": GROUP_ACCESSORIES, "Lanyard": GROUP_ACCESSORIES,
    "Pin": GROUP_ACCESSORIES, "Rug": GROUP_ACCESSORIES,
    "Snapback": GROUP_ACCESSORIES, "Socks": GROUP_ACCESSORIES,
    "Underwear": GROUP_ACCESSORIES, "Boxers": GROUP_ACCESSORIES,
}
for _c in _SHOE_CATEGORIES:
    CATEGORY_GROUPS[_c] = GROUP_SHOES

# Live-auction shoe notes that are nothing but sizes, e.g. "SHOE: 12",
# "SHOE: 7, SHOE: 8, SHOE: 10.5", "SHOE: 11 (4 PAIRS)", "SHOE: RANDOM". These used to fall
# into Others; they're unambiguously shoes. Mixed notes like
# "TOP: XL | SHOE: 11 | BOTTOM: 40" deliberately do NOT match.
SHOE_ONLY_NOTE = re.compile(r'^\s*SHOES?\b', re.IGNORECASE)
NON_SHOE_WORDS = re.compile(
    r'\b(TOPS?|BOTTOMS?|SHIRTS?|TEES?|PANTS?|SHORTS?|HOODIES?|JERSEYS?|JACKETS?|SWEATS?)\b',
    re.IGNORECASE,
)


def is_watson_entry(entry):
    text = " ".join(str(entry.get(k) or "") for k in ("raw", "name", "sku")).upper()
    return "WATSON" in text or "WTSN" in text


def group_bucket_key(entry):
    """Map one parsed note entry to the broad dashboard bucket."""
    category = entry["bucket_key"]
    if category == NEEDS_REVIEW:
        return NEEDS_REVIEW
    group = CATEGORY_GROUPS.get(category)
    raw = entry.get("raw") or ""
    if group is None and SHOE_ONLY_NOTE.match(raw) and not NON_SHOE_WORDS.search(raw):
        group = GROUP_SHOES
    if group is None:
        group = OTHERS
    if is_watson_entry(entry):
        return WATSON_PREFIX + group
    return group


SIZE_PATTERN = re.compile(r'[-\u2013\u2014]\s*Size\s+(\S+)$', re.IGNORECASE)
STANDARD_SIZE_TOKEN = re.compile(r'^(XXS|XS|S|M|L|XL|XXL|XXXL|2XL|3XL|4XL|\d{1,3}(\.\d+)?)$', re.IGNORECASE)
QTY_PREFIX_PATTERN = re.compile(r'^\(?\s*QTY?:?\s*\d+\s*\)?\s*', re.IGNORECASE)
SKU_PREFIX_PATTERN = re.compile(r'^[A-Z0-9]+-[A-Z]+-', re.IGNORECASE)
SKU_SUFFIX_PATTERN = re.compile(r'[-\u2013\u2014]\s*SKU:\s*(\S+)\s*$', re.IGNORECASE)

SIZE_WORD = r'(XXS|XS|S|M|L|XL|XXL|XXXL|2XL|3XL|4XL)'
ALL_SIZE_WORD = r'(XXS|XS|SMALL|S|MEDIUM|M|LARGE|L|X-?LARGE|XL|XX-?LARGE|XXL|2XL|XXX-?LARGE|3XL|4XL)'
SIZE_WORD_NORMALIZE = {
    "SMALL": "S", "MEDIUM": "M", "LARGE": "L",
    "XLARGE": "XL", "X-LARGE": "XL",
    "XXLARGE": "XXL", "XX-LARGE": "XXL",
    "XXXLARGE": "3XL", "XXX-LARGE": "3XL",
}
ALL_SIZE_LINE = re.compile(rf'^ALL\s+{ALL_SIZE_WORD}$', re.IGNORECASE)
QTY_SIZE_LINE = re.compile(rf'^(\d+)\s*{SIZE_WORD}$', re.IGNORECASE)
BARE_NUMBER = re.compile(r'^\d+$')


def split_multi_item_note(raw_note):
    """A single order's seller_note can contain multiple lines (one per line
    item, or one per size in a size-breakdown), separated by our ' | '
    flattening or a raw newline from the API."""
    parts = re.split(r'\s*\|\s*|\r?\n', raw_note or "")
    return [p.strip() for p in parts if p.strip()]


def extract_size(note):
    """Pull the size off a single note line. Only returns a value we're
    confident is actually a size (not a color) - returns '' otherwise."""
    note = note.strip()
    m = SIZE_PATTERN.search(note)
    if m:
        return m.group(1)
    parts = note.split('-')
    if len(parts) >= 2:
        last = parts[-1].strip()
        if STANDARD_SIZE_TOKEN.match(last):
            return last
    return ""


def extract_color(note):
    """Pull the color/variant off a single note line, when present."""
    note = note.strip()
    note = QTY_PREFIX_PATTERN.sub('', note).strip()

    if '(' in note and ')' in note:
        m = re.search(r'\(([^)]+)\)', note)
        if m:
            return m.group(1).strip().upper()
        return ""

    parts = note.split('-')
    if extract_size(note) and len(parts) >= 3:
        candidate = parts[-2].strip()
        if candidate and not candidate.isdigit():  # a bare number is a batch code, not a color
            return candidate.upper()

    return ""


def is_junk_key(key):
    key = key.strip()
    if len(key) < 3:
        return True
    if BARE_NUMBER.match(key):
        return True
    if QTY_SIZE_LINE.match(key):
        return True
    if ALL_SIZE_LINE.match(key):
        return True
    return False


def parse_single_line(line):
    """
    Parse one note line into a dict: {bucket_key, name, sku, color, size, is_descriptive}

    If the line ends with "- SKU: XXXX", that's peeled off first and used to
    populate the sku field - everything before it is then parsed exactly as
    it always has been (so this is purely additive to the existing formats).
    """
    explicit_sku = ""
    suffix_match = SKU_SUFFIX_PATTERN.search(line)
    if suffix_match:
        explicit_sku = suffix_match.group(1).strip()
        line = SKU_SUFFIX_PATTERN.sub('', line).strip()

    result = _parse_single_line_core(line)
    if explicit_sku:
        result["sku"] = explicit_sku
    return result


def _parse_single_line_core(line):
    stripped = QTY_PREFIX_PATTERN.sub('', line.strip()).strip()

    if SKU_PREFIX_PATTERN.match(stripped):
        # SKU style: "WTSN026-DNMSHT-07-LT WASH-M" - check this FIRST, since a
        # trailing annotation like "(3 JERSEY)" can otherwise look descriptive.
        parts = stripped.split('-')
        category_name = match_category_code(parts)
        color = extract_color(line)
        size = extract_size(line)
        clean_sku = SIZE_PATTERN.sub('', stripped).strip()  # drop redundant "- Size X" suffix
        return {
            "bucket_key": category_name,
            "name": "",
            "sku": clean_sku,
            "color": color,
            "size": size,
            "is_descriptive": False,
        }

    if '(' in stripped:
        # Descriptive style: "WATSON BONES SNEAKERS (BUMBLEBEE) - Size 11.5"
        base = SIZE_PATTERN.sub('', stripped).strip()
        name = base.split('(')[0].strip().upper()
        color = extract_color(line)
        size = extract_size(line)
        bucket_key = match_known_category_name(name) or OTHERS
        return {
            "bucket_key": bucket_key,
            "name": name,
            "sku": "",
            "color": color,
            "size": size,
            "is_descriptive": True,
        }

    # Plain-language name with a size suffix but no color, e.g.
    # "BLACK LEATHER CROSS SHORTS - Size 38" - has spaces, so it's words,
    # not a SKU code, even though it contains dashes.
    size_match = SIZE_PATTERN.search(stripped)
    if size_match:
        name_part = SIZE_PATTERN.sub('', stripped).strip()
        if ' ' in name_part:
            name_upper = name_part.upper()
            bucket_key = match_known_category_name(name_upper) or OTHERS
            return {
                "bucket_key": bucket_key,
                "name": name_upper,
                "sku": "",
                "color": "",
                "size": size_match.group(1),
                "is_descriptive": True,
            }

    # Bare descriptive name - no parens, no recognizable "- Size X" suffix,
    # but still plain language (has a space) rather than a SKU code, e.g.
    # "WOMEN'S RHINESTONE BELT" or "BLACK BOOST PIN". Very common for
    # accessories, which often don't carry size/color info in the note at
    # all. Try the full known-category match before giving up. A real match
    # returns that category; no match still returns Others (not a one-off
    # literal-name bucket) - is_junk_key() downstream is what decides if
    # this should actually be NEEDS REVIEW instead (too short, a bare
    # number, a stray fragment), independent of category matching.
    if ' ' in stripped:
        bucket_key = match_known_category_name(stripped.upper()) or OTHERS
        return {
            "bucket_key": bucket_key,
            "name": stripped.upper(),
            "sku": "",
            "color": extract_color(line),
            "size": extract_size(line),
            "is_descriptive": True,
        }

    # Last-resort SKU-style fallback - only for genuinely code-like text
    # (no spaces anywhere), since real SKUs were already caught above.
    parts = stripped.split('-')
    if len(parts) >= 2 and ' ' not in stripped:
        category_name = match_category_code(parts)
        color = extract_color(line)
        size = extract_size(line)
        clean_sku = SIZE_PATTERN.sub('', stripped).strip()
        return {
            "bucket_key": category_name,
            "name": "",
            "sku": clean_sku,
            "color": color,
            "size": size,
            "is_descriptive": False,
        }

    # Neither format recognized - single word, no dash, no space
    return {
        "bucket_key": NEEDS_REVIEW,
        "name": "",
        "sku": "",
        "color": "",
        "size": "",
        "is_descriptive": False,
    }


def parse_note_lines(lines):
    """
    Walk a note's lines in order, resolving "ALL 3XL" size declarations and
    "2 M" orphan size/qty breakdowns (see parse_single_line for the base
    per-line parsing). Returns a list of entries, one per unit.
    """
    entries = []
    pending_size = None
    last_parsed = None

    for line in lines:
        all_size_match = ALL_SIZE_LINE.match(line)
        if all_size_match:
            raw_size = all_size_match.group(1).upper().replace('-', '')
            pending_size = SIZE_WORD_NORMALIZE.get(raw_size, raw_size)
            continue

        qty_size_match = QTY_SIZE_LINE.match(line)
        if qty_size_match and last_parsed:
            qty = int(qty_size_match.group(1))
            size = qty_size_match.group(2).upper()
            entry = dict(last_parsed)
            entry["size"] = size
            entry["qty"] = qty
            entry["raw"] = line
            entries.append(entry)
            continue

        parsed = parse_single_line(line)
        if is_junk_key(parsed["bucket_key"]):
            parsed["bucket_key"] = NEEDS_REVIEW

        if not parsed["size"] and pending_size:
            parsed["size"] = pending_size

        parsed["qty"] = 1
        parsed["raw"] = line
        entries.append(parsed)

        if parsed["bucket_key"] != NEEDS_REVIEW:
            last_parsed = parsed

    return entries


def bucket_orders(orders):
    """
    Takes a list of order dicts (from Get Order Detail) and returns a dict of
    bucket_key -> list of item dicts.

    Every order produces exactly ONE row in its bucket, no matter how many
    lines its note contained:
      - Lines spanning 2+ DIFFERENT CATEGORIES -> one row in Bundles
      - MORE THAN ONE UNIT, even if every item is the same product or
        category -> one row in Bundles (so a label is never bought for an
        order that might only be partly in stock)
      - A single unit -> one simple row in its product bucket
      - All lines unparseable -> one row in Needs Review

    This is enforced for real: the "Ship all in this bucket" button in the
    dashboard collects every order_id shown in a bucket and ships each one
    once. A duplicated order_id across two rows would mean two separate
    label purchases for the same order.
    """
    buckets = {}

    for o in orders:
        raw_note = o.get("seller_note", "")
        lines = split_multi_item_note(raw_note)
        if not lines:
            continue

        entries = parse_note_lines(lines)
        if not entries:
            continue

        # Fine category is kept on each entry for the slip/Excel; the
        # bucket the order lands in is decided by the broad group.
        for e in entries:
            e["category"] = e["bucket_key"]
            e["group_key"] = group_bucket_key(e)

        real_entries = [e for e in entries if e["group_key"] != NEEDS_REVIEW]
        distinct_categories = set(e["group_key"] for e in real_entries)

        if not real_entries:
            target_bucket = NEEDS_REVIEW
            display_entries = entries
        elif len(distinct_categories) >= 2:
            target_bucket = BUNDLES
            display_entries = entries
        else:
            target_bucket = real_entries[0]["group_key"]
            # A line like "PRODUCT - 10 JERSEYS" with no size of its own is
            # just a header identifying the product - drop it once real
            # sized breakdown lines exist, so totals aren't inflated.
            sized = [e for e in real_entries if e["size"]]
            display_entries = sized if sized else real_entries
            # ANY order with more than one unit goes to Bundles, even when
            # every item is the same category/product. One item might be in
            # stock and the other not - a label must never be bought for an
            # order that can only be partly fulfilled. Only true single-unit
            # orders stay in their product bucket.
            if sum(e["qty"] for e in display_entries) > 1:
                target_bucket = BUNDLES

        total_units = sum(e["qty"] for e in display_entries)

        if len(display_entries) == 1 and display_entries[0]["qty"] == 1:
            # Simple case - one clean line, shown directly
            e = display_entries[0]
            item = {
                "order_id": o.get("id", ""),
                "name": e["name"],
                "sku": e["sku"],
                "color": e["color"],
                "size": e["size"],
                "category": e["category"],
                "full_note": raw_note,
                "create_time": o.get("create_time", ""),
                "total_amount": o.get("payment", {}).get("total_amount", ""),
            }
        else:
            # Multiple lines for this order in this bucket - ONE row,
            # expandable, so "Ship all" only ever sees this order_id once.
            item = {
                "order_id": o.get("id", ""),
                "items_detail": [
                    {
                        "line": e["raw"], "name": e["name"], "sku": e["sku"],
                        "color": e["color"], "size": e["size"], "qty": e["qty"],
                        "category": e["category"],
                    }
                    for e in display_entries
                ],
                "total_units": total_units,
                "full_note": raw_note,
                "create_time": o.get("create_time", ""),
                "total_amount": o.get("payment", {}).get("total_amount", ""),
            }

        buckets.setdefault(target_bucket, []).append(item)

    return buckets