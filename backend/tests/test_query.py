"""Recipe query over precomputed records: diet filter, keyword search, sort, pagination."""
import pytest

import query


@pytest.fixture
def records():
	return [{"Recipe_name": name, "Diet_type": diet, "Cuisine_type": cuisine, "protein": p, "carbs": c, "fat": f, "Protein_to_Carbs_ratio": None if c == 0 else p / c, "Carbs_to_Fat_ratio": None if f == 0 else c / f} for name, diet, cuisine, p, c, f in [("Tofu Bowl", "vegan", "asian", 20.0, 50.0, 10.0), ("Lentil Soup", "vegan", "indian", 18.0, 70.0, 5.0), ("Steak", "keto", "american", 80.0, 0.0, 60.0), ("Egg Cups", "keto", "american", 30.0, 4.0, 0.0), ("Pho", "paleo", "south east asian", 60.0, 270.0, 400.0), ("Guacamole", "vegan", "mexican", 2.0, 8.0, 15.0), ]]


def test_diet_filter(records):
	out = query.select(records, diet="vegan")
	assert out["total"] == 3
	assert all(r["diet"] == "vegan" for r in out["items"])


def test_keyword_search_matches_name_diet_cuisine(records):
	assert query.select(records, search="guacamole")["total"] == 1
	assert query.select(records, search="american")["total"] == 2
	assert query.select(records, diet="vegan", search="indian")["total"] == 1
	assert query.select(records, search="nothing")["total"] == 0


def test_sort_and_order(records):
	asc = query.select(records, sort="protein", order="asc")
	assert [r["protein"] for r in asc["items"]] == sorted(r["protein"] for r in records)
	desc = query.select(records, sort="protein", order="desc")
	assert desc["items"][0]["name"] == "Steak"
	by_name = query.select(records, sort="name", order="asc")
	assert by_name["items"][0]["name"] == "Egg Cups"


def test_pagination(records):
	page1 = query.select(records, page=1, pageSize=2)
	assert page1["total"] == 6 and page1["totalPages"] == 3 and len(page1["items"]) == 2
	page3 = query.select(records, page=3, pageSize=2)
	assert len(page3["items"]) == 2
	overflow = query.select(records, page=99, pageSize=2)
	assert overflow["page"] == 3
	empty = query.select([], page=5)
	assert empty["page"] == 1 and empty["totalPages"] == 1 and empty["items"] == []


def test_ratios_json_safe(records):
	import json

	out = query.select(records)
	json.dumps(out, allow_nan=False)
	steak = next(r for r in out["items"] if r["name"] == "Steak")
	assert steak["proteinToCarbs"] is None
	eggs = next(r for r in out["items"] if r["name"] == "Egg Cups")
	assert eggs["carbsToFat"] is None
