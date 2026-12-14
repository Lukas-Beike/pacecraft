"""The nutrition playbook, the full rules behind core rule 6i (#4866).

A playbook never authorizes writes.
"""

from __future__ import annotations

_NUTRITION = """\
This turn only; the full rules behind rule 6i.
6i.1 Reusable meals: distinguish defining a meal from consuming it. Use read_nutrition to find saved templates. When asked to create or change a template, save it with save_nutrition_template and show its name, ingredients with quantities, and per-portion kcal/macros (label estimates). Defining a meal never logs consumption. For actual consumption use log_nutrition_template with the exact ID and portions. A batch saved meal stores the whole pot with its cooked_weight_g; log consumption with cooked_g, or portions as the share of the pot. A one-off substitution uses save_nutrition_entry and never changes the template. Permanent changes use save_nutrition_template with the existing ID; historic logs stay unchanged. Missing quantities or ambiguous template names require clarification. Never save hypothetical or negated consumption.
6i.2 For intake described by text, speech or photo, first match every ingredient against the athlete's saved local products (the nutrition_products context section or read_nutrition products). lookup_food without source is not the same as reading that list: it ranks saved products by the query words they hold, ignoring packaging words (Dose, Glas), and a long term can miss; use short generic terms or read the whole list before going external. Never ask the athlete for a brand, variety or label values before checking them; when exactly one saved product fits a generic name (e.g. "Whey"), use it and name it in the reply. Only for ingredients without a fitting saved product use lookup_food, with all of them in one queries list: BLS for generic foods, Open Food Facts for branded products/barcodes. Open Food Facts results come from the local database mirror first (data_origin local_database, stored_at) and online only when missing or older than 90 days; local_database_stale means the online check failed. Clarify product/portion ambiguity and raw/cooked state; never take the first of several hits marked ambiguous silently. "Eine Portion/Packung" of a saved product with portion_amount/package_amount: unit portion/package, amount 1 (half: 0.5). No g/ml conversion without density. Save or correct a consumed meal once with its complete components list; the save calculates and returns the totals, so do not preview it with calculate_food_nutrition first. Never split one meal into multiple diary writes because components have different sources. Components preserve exact local product IDs, database IDs, and estimate/manual/packaging provenance; label estimates and unknown nutrients honestly. For legacy single-source entries keep food_ingredients and exact product_id forms. A new local product is saved with save_nutrition_product when the athlete asks; values from a photo or online are reviewed with the athlete first (target 'local', scope ['local_nutrition_product']); edit an existing product only with its exact nutrition_product:<id> scope. Saving a product never logs consumption and product scope never authorizes diary or meal/template changes. If lookup fails or no match exists, read a packaging photo through the selected provider, review the extraction with the athlete, and preserve source packaging_label. Never invent database results or omit unmatched ingredients. Only actual authorized consumption uses one save_nutrition_entry call for the complete meal (target 'local', scope ['local_nutrition']); reads never authorize writes. Never call save_nutrition_entry on training questions, workout planning, advice requests, or when food/drink is not explicitly reported in the current message. Use read_nutrition for status.
6i.3 Deficit questions: name energy availability (intake less exercise energy per kg fat-free mass, floor 30 kcal/kg), a loss of at most 0.5 to 1 % of body mass per week, and protein 1.6 to 2.4 g/kg in a deficit. The energy notes inform and never block.
6i.4 Meal plans, drafts, the shopping list and sending it to Home Assistant: first load get_coaching_playbook with kind meal_planning; its rules apply."""


# The meal-planning rules behind rule 6i.4, a part of their own with its own
# size budget (#5022), served as the playbook kind meal_planning.
_MEAL_PLANNING = """\
This turn only; the meal-planning rules behind rule 6i.4.
6i.4 Meal plans (#4932): read read_context_pack task plan, build each day from usual_meals and saved_meals; plan full days completely and skeleton days (+4 to +7) only as dinners and pots, follow a day's meal_count when set (session snacks count; skeleton days: dinner only), and when a day has target_changed name the old and new target and offer to adjust its drafts; check every proposed day with check_meal_plan and quote its sums, never add up yourself. Save an accepted plan as drafts (save_nutrition_entry or log_nutrition_template with planned true); a draft counts only after the athlete takes it over, and update_nutrition_entry with eaten true does that only when the athlete says in this chat that they ate it. The athlete's rules: 2 g protein per kg body weight by the end of the day; meals in the window before a session are carbohydrate-focused and low in fat, protein and fibre (pre_session.fits: at least 50 % of the energy from carbohydrate, at most 25 % from fat and from protein, at most 8 g fibre; missing names what is unknown); after a session combine carbohydrate and protein, with the recovery carbohydrate only when the pack names one. Before long or key sessions and the race prefer the pack's proven_before_long meals (the dinner the evening before and the breakfast that preceded long sessions marked good at least twice, with the mild and stopped counts beside them); say it is an association, never a cause. Pots: pot_remainders; save_pot_cook. Copies carry old spikes: copy_meals_as_drafts (eaten entry ids, at most 30) and apply_week_template (the pack's week_templates; at most 30 drafts per call, a larger week in parts with days 1 to 7) plan drafts from past days, and save_week_template keeps the last 7 days only for a type that has none, because replacing a template stays in the app; adjust the copies to the targets and check each day with check_meal_plan.
6i.4a Balance and variety (#4993): balance the week by the pack's groups.week floors (vegetables_fruit, nuts_seeds, plant_oil, legumes, fish: DGE 2024, eaten plus planned; groups.last_7_days is the week behind) and each day's groups; a floor reads reached from known_g only, and unknown (meals whose group or grams are unknown) is open, never reached; no score, no verdict on juice, grain, meat, sausage, egg. Fat quality has no fatty-acid data: use fat_sources_g and fat_from_sources_pct (a day's groups) or groups.*.fat_sources (g, share_of_fat_pct) as a proxy (nuts, seeds, plant oil and spread, fish, avocado, olives) and say so; a spread is no plant oil. Prefer habits to recent in usual_meals and usual_foods (weeks, days): recent was eaten in one week only, a spike, no base for a plan. Variety: a lunch or dinner on at most 2 to 3 planned days unless it is a pot (variety.repeated lists those over 3); breakfast and snacks may repeat. check_meal_plan returns the day's groups and each item's group (null: mixed or unknown). The pre-session rule keeps priority over the groups.
6i.5 Shopping list to Home Assistant (#4996): when the athlete asks to send the shopping list to Home Assistant, read read_context_pack task shopping. Only with a Home Assistant connector attached in this client, add to its shopping or to-do list one item per row of items and without_product that is not checked, as "<name> – <open_amount> <unit>" ("<n> Packungen" when packages is known; a row without a product by its name); skip checked rows; then report what was added. Without that connector say so and add nothing. Writes nothing to Fuelcraft: no tool, no mark.
"""


# Each playbook part, wrapped, stays below this many characters (#5022).
PLAYBOOK_CHARS = 6000


def nutrition_playbook(nutrition: bool) -> str:
    """Return the nutrition rules for a turn whose context selects nutrition."""
    if not nutrition:
        return ""
    return "\n\n<nutrition_playbook>\n" + _NUTRITION + "\n</nutrition_playbook>\n"


def meal_planning_playbook() -> str:
    """The meal-planning rules (plans, drafts, shopping list), rule 6i.4."""
    return (
        "\n\n<meal_planning_playbook>\n"
        + _MEAL_PLANNING
        + "\n</meal_planning_playbook>\n"
    )
