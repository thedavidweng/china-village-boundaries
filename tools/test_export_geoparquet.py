import unittest

from export_geoparquet import dedupe_columns


class DedupeColumnsTests(unittest.TestCase):
    def test_suffixes_do_not_collide_with_source_columns(self):
        for columns in (
            ["name", "name", "name_2"],
            ["name", "name_2", "name"],
        ):
            with self.subTest(columns=columns):
                result = dedupe_columns(columns)
                self.assertEqual(len(result), len(set(result)))
                self.assertEqual(result[columns.index("name_2")], "name_2")

    def test_existing_names_and_ordinary_duplicates_keep_their_order(self):
        cases = (
            ([], []),
            (["name", "geometry"], ["name", "geometry"]),
            (["name", "name", "name"], ["name", "name_2", "name_3"]),
            (
                ["name", "name", "name_2", "name_2", "name_3"],
                ["name", "name_4", "name_2", "name_2_2", "name_3"],
            ),
            (["村名", "村名", "村名_2"], ["村名", "村名_3", "村名_2"]),
        )
        for columns, expected in cases:
            with self.subTest(columns=columns):
                self.assertEqual(dedupe_columns(columns), expected)


if __name__ == "__main__":
    unittest.main()
