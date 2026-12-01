"""Recipe filtering/search/sort/pagination over the precomputed cleaned records (no pandas needed).

The blob trigger already cleaned and stored every recipe as a JSON record; interactive queries are
plain list operations on that cache, so a request never touches the raw CSV or recomputes analysis.
"""


def _num(value, digits=2):
	if value is None:
		return None
	return round(float(value), digits)


def _recipe(r):
	return {"name": r["Recipe_name"], "diet": r["Diet_type"], "cuisine": r["Cuisine_type"], "protein": _num(r["protein"]), "carbs": _num(r["carbs"]), "fat": _num(r["fat"]), "proteinToCarbs": _num(r["Protein_to_Carbs_ratio"], 3), "carbsToFat": _num(r["Carbs_to_Fat_ratio"], 3), }


def select(records, diet="all", search="", sort="protein", order="desc", page=1, pageSize=10):
	subset = records if diet == "all" else [r for r in records if r["Diet_type"] == diet]
	if search:
		term = search.strip().lower()
		subset = [r for r in subset if any(term in str(r[k] or "").lower() for k in ("Recipe_name", "Diet_type", "Cuisine_type"))]
	column = {"protein": "protein", "carbs": "carbs", "fat": "fat", "name": "Recipe_name"}[sort]
	subset = sorted(subset, key=lambda r: (r[column] is None, r[column] if r[column] is not None else ""), reverse=(order == "desc"))
	total = len(subset)
	pages = max(1, -(-total // pageSize))
	page = min(page, pages)
	start = (page - 1) * pageSize
	return {"items": [_recipe(r) for r in subset[start:start + pageSize]], "page": page, "pageSize": pageSize, "total": total, "totalPages": pages, }
