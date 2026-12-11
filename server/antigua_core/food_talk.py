"""Is this turn about food? (2026-12-09)

The cooking topic used to cover only the recipe routes, so "is avocado good for
you" or "what should we have for dinner" went to the general chat and were
answered in the house voice. A pack that owns cooking now answers every food
question (user decision 2026-12-09), wherever the router sent it: voices.owner
asks this for chat and knowledge turns.

English only: Spanish turns have their own owner (a pack's languages:).
"""

from __future__ import annotations

import re

_WORDS = r"""
food foods foodie eat eats eating ate eaten edible meal meals snack snacks snacking hungry starving
breakfast brunch lunch dinner supper dessert desserts appetizer appetizers leftovers takeout
cook cooks cooking cooked cooker bake baking baked bakes roast roasting fry frying fried grill grilling
grilled saute simmer boil boiling marinate marinade recipe recipes ingredient ingredients
kitchen oven stove skillet crockpot instant\s?pot air\s?fryer
restaurant restaurants diner cafe bakery taqueria pizzeria buffet
delicious tasty yummy flavor flavors spicy savory
calorie calories protein carbs vegan vegetarian gluten keto
fruit fruits vegetable vegetables veggies meat meats beef pork chicken ham bacon sausage steak
fish salmon tuna shrimp seafood egg eggs cheese milk butter yogurt cream bread toast tortilla tortillas
rice beans pasta noodles spaghetti pizza burger burgers taco tacos burrito burritos enchilada enchiladas
tamale tamales quesadilla nachos salsa guacamole mole pozole menudo soup stew chili salad sandwich
sandwiches fries potato potatoes tomato tomatoes onion onions garlic pepper peppers avocado avocados
apple apples banana bananas oranges lemon lime berries strawberries grapes mango watermelon
cake cakes cookie cookies pie pies brownie brownies cupcake cupcakes candy chocolate ice\s?cream flan
churro churros pastry pastries donut donuts doughnut cereal oatmeal pancake pancakes waffle waffles
salt flour spice spices herbs cinnamon vanilla syrup sauce gravy ketchup mustard mayo
coffee tea juice smoothie soda wine beer cocktail
"""
_FOOD_RE = re.compile(r"\b(?:" + "|".join(_WORDS.split()) + r")\b", re.IGNORECASE)
# Words that look like food but aren't, in what the house asks.
_NOT_FOOD_RE = re.compile(r"\b(?:apple\s+(?:tv|music|watch|store)|eat(?:ing)?\s+(?:up|away)|"
                          r"what'?s\s+eating|red\s+hot\s+chili(?:\s+peppers?)?|"
                          r"black\s?berry\s+phone|raspberry\s+pi|cookies?\s+(?:in|on|from)\s+(?:the\s+)?(?:browser|site|chrome))",
                          re.IGNORECASE)


def is_food(text: str) -> bool:
    """True when text talks about food, drink, eating or cooking."""
    if not text:
        return False
    cleaned = _NOT_FOOD_RE.sub(" ", text)
    return bool(_FOOD_RE.search(cleaned))
