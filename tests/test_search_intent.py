import unittest
from search_intent import SEARCH_EXAMPLES, interpret_search


class SearchIntentTests(unittest.TestCase):
    def test_acceptance_examples(self):
        for query, expected in SEARCH_EXAMPLES:
            with self.subTest(query=query):
                self.assertEqual(interpret_search(query)["intent"], expected)

    def test_location_words_survive_intent_cleanup(self):
        self.assertEqual(interpret_search("Airbnb Nairobi")["cleaned_query"], "nairobi")
        self.assertEqual(interpret_search("Nyumba za kupanga Ruiru")["cleaned_query"], "ruiru")

    def test_generic_property_search_does_not_force_rentals(self):
        result = interpret_search("property in Kenya")
        self.assertEqual(result["category"], "all")
        self.assertEqual(result["cleaned_query"], "")

    def test_unknown_query_is_preserved(self):
        self.assertEqual(interpret_search("TRM near Garden City")["cleaned_query"], "TRM near Garden City")


if __name__ == "__main__":
    unittest.main()
