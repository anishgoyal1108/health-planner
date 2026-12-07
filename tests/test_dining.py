"""dining.py (the example menu provider): menu and label parsing; diet.py: the filter and item roles.

The fixtures are trimmed pages with the menu site's markup and made-up items."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import diet  # noqa: E402
import dining  # noqa: E402

FIX = HERE / "fixtures"


def item(name, ingredients="", icons=(), label=True, **kw):
    return {"name": name, "ingredients": ingredients, "icons": list(icons), "label": label, **kw}


class Parse(unittest.TestCase):
    def test_menu(self):
        m = dining.parse_menu((FIX / "menu.html").read_text(encoding="utf-8"))
        self.assertEqual(list(m), ["Breakfast", "Lunch"])
        self.assertEqual([i["name"] for i in m["Breakfast"]], ["Bacon Bits", "Turkey Breakfast Sausage Patty"])
        self.assertEqual(m["Breakfast"][0]["icons"], ["Contains pork"])
        self.assertEqual(m["Breakfast"][1]["rec"], "080074*1")
        self.assertEqual({i["station"] for i in m["Lunch"]}, {"Sprouts", "Chef's Corner"})
        self.assertIn("vegan", m["Lunch"][0]["icons"])

    def test_label(self):
        lab = dining.parse_label((FIX / "label-sausage.html").read_text(encoding="utf-8"))
        self.assertEqual((lab["serving"], lab["kcal"], lab["p"], lab["c"], lab["f"]), ("1 each", 80.0, 8.0, 1.0, 5.0))
        self.assertTrue(lab["ingredients"].startswith("Turkey Breakfast Sausage Patty (Turkey"))
        ham = dining.parse_label((FIX / "label-ham.html").read_text(encoding="utf-8"))
        self.assertIn("Ham", ham["ingredients"])
        self.assertEqual(diet.excluded(item("Diced Ham", ham["ingredients"])), "ingredients: ham")

    def test_safe(self):
        self.assertEqual(diet.safe("[[x]] #tag `code` <b>|"), "x tag code b")


class Excluded(unittest.TestCase):
    def test_pork_icon(self):
        self.assertEqual(diet.excluded(item("Mexican Charro Bean", icons=["Contains pork"])), "pork icon")

    def test_beef_without_an_icon_is_caught_by_ingredients(self):
        self.assertEqual(diet.excluded(item("Pot Roast", "Beef Chuck, Carrots, Onions")), "ingredients: beef")

    def test_vegan_icon_clears_a_meat_name(self):
        self.assertIsNone(diet.excluded(item("Vegan Spicy Pepper Beef Stir Fry", "Plant-based beef (soy)", ["vegan"])))

    def test_turkey_sausage_kept(self):
        self.assertIsNone(diet.excluded(item("Turkey Breakfast Sausage Patty", "Turkey, Mechanically Separated Turkey, Water")))
        self.assertIsNone(diet.excluded(item("Turkey Bacon", "Turkey, Water, Salt")))

    def test_hard_words(self):
        self.assertEqual(diet.excluded(item("Pepperoni Pizza", "Cheese, Dough")), "name: pepperoni")
        self.assertEqual(diet.excluded(item("Southern Fried Chicken & Swiss Bacon Sand", "Chicken")), "name: bacon")

    def test_soft_words_need_ingredients(self):
        self.assertIsNone(diet.excluded(item("Udi's Burger Bun", "Water, Tapioca Starch, Brown Rice Flour")))
        self.assertEqual(diet.excluded(item("Classic Burger", "Ground Beef, Salt")), "ingredients: beef")
        self.assertIn("no ingredients", diet.excluded(item("Meatball Sub", label=False)))
        self.assertIn("no ingredients", diet.excluded(item("Chicken Bacon Ranch", label=False)))

    def test_gelatin_and_casings(self):
        self.assertEqual(diet.excluded(item("Fruit Parfait", "Yogurt, Gelatin, Strawberries")), "ingredients: gelatin")
        self.assertEqual(diet.excluded(item("Chicken Sausage", "Chicken, Spices, In A Natural Casing")), "ingredients: natural casing")


class Milk(unittest.TestCase):
    """The `milk` entry: no milk to drink; cheese, yogurt, dairy in dishes and non-dairy or lactose-free milk are fine."""

    def test_milk_drinks_out(self):
        for n in ("2% Milk", "Chocolate Milk", "milk (2 cups) + granola bar", "PB sandwich + milk", "Vanilla Milkshake"):
            self.assertEqual(diet.excluded_name(n), "milk drink", n)
        self.assertEqual(diet.excluded(item("Skim Milk", "Skim Milk, Vitamin D3")), "milk drink")

    def test_other_dairy_and_non_dairy_in(self):
        for n in ("Oat Milk", "Lactose-Free Milk", "Milk Chocolate Chip Cookie", "Buttermilk Fried Chicken", "Coconut Milk Curry",
                  "Sweet Lassi", "Greek yogurt + banana", "Mac and Cheese", "string cheese ×2 + granola bar"):
            self.assertIsNone(diet.excluded_name(n), n)


class Roles(unittest.TestCase):
    def test_roles(self):
        r = lambda name, kcal, p=0, c=0, f=0, station="Grill": diet.role({"name": name, "kcal": kcal, "p": p, "c": c, "f": f, "station": station})  # noqa: E731
        self.assertEqual(r("Grilled Chicken Breast", 227, 24, 4, 12), "protein")
        self.assertEqual(r("Steamed Broccoli", 30, 3, 6, 0), "veg")
        self.assertEqual(r("Jasmine Rice", 200, 4, 44, 0), "starch")
        self.assertIsNone(r("Grated Parmesan Cheese", 113, 11, 0, 11))
        self.assertIsNone(r("Tortilla Chip", 162, 4, 32, 2))
        self.assertIsNone(r("Chocolate Chip Cookie", 210, 2, 30, 9))
        self.assertIsNone(r("Ranch Dressing", 140, 0, 2, 14))
        self.assertIsNone(r("Croissant", 230, 5, 26, 12, station="Bakery"))


class Configured(unittest.TestCase):
    """DIET_EXCLUDE is a list: the built-in groups, plain words, or nothing."""

    def tearDown(self):
        diet.set_diet(["beef", "pork", "milk"])

    def test_plain_word(self):
        diet.set_diet(["peanut"])
        self.assertEqual(diet.excluded(item("Thai Noodles", "Rice Noodles, Peanuts, Lime")), "contains peanut")
        self.assertEqual(diet.excluded_name("peanut butter sandwich"), "name: peanut")
        self.assertIsNone(diet.excluded(item("Classic Burger", "Ground Beef, Salt")))

    def test_empty_keeps_everything(self):
        diet.set_diet([])
        self.assertIsNone(diet.excluded(item("Diced Ham", "Ham", ["Contains pork"])))
        self.assertIsNone(diet.excluded_name("2% Milk"))

    def test_only_pork(self):
        diet.set_diet(["pork"])
        self.assertEqual(diet.excluded(item("Mexican Charro Bean", icons=["Contains pork"])), "pork icon")
        self.assertIsNone(diet.excluded(item("Pot Roast", "Beef Chuck, Carrots, Onions")))


if __name__ == "__main__":
    unittest.main()
