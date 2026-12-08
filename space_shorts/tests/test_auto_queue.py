import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import refill  # noqa: E402
import render  # noqa: E402

SOURCE = {'nasa_id': 'X 1', 'title': 'Black Hole Simulation', 'center': 'GSFC', 'category': 'cosmic-mysteries',
          'description': 'A simulation shows 2 black holes orbiting in gas.', 'download': 'https://images-assets.nasa.gov/v.mp4'}
SHOTS = [{'start': i * 10.0, 'x': 0.5, 'shows': 'gas', 'striking': 5} for i in range(8)]
DAY = dt.date(2026, 12, 9)
ENDINGS = ['Hot gas glows around both of them tonight.', 'Their shared orbit slowly tightens with every single pass.',
           'A powerful computer calculated each swirl you now see.', 'Ultraviolet colour marks where matter grows extremely warm.',
           'Thin streams keep feeding the pair from outer rings.', 'Keep watching, because something strange happens before long.']


def draft(**changes):
    value = {'title': 'What happens when two black holes meet?',
             'scenes': [{'shot': i, 'caption': 'TWO BLACK HOLES', 'voice': ''}
                        for i in range(6)]}
    for scene, ending in zip(value['scenes'], ENDINGS):
        scene['voice'] = 'Two bright monsters are circling. ' + ending
    value.update(changes)
    return value


class Gates(unittest.TestCase):
    def test_single_master_story_passes_the_publisher_check(self):
        topic, plan = refill.build(SOURCE, SHOTS, draft(), DAY)
        render.validate_plan(plan, topic, reviewed=True)
        self.assertEqual([s['in_point'] for s in plan['scenes']], [0, 10, 20, 30, 40, 50])
        self.assertEqual(topic['assets'][0]['source_label'], 'NASA VISUALIZATION')

    def test_invented_number_is_rejected(self):
        bad = draft(title='Can 900 black holes meet?')
        with self.assertRaisesRegex(ValueError, 'numbers not in the source'):
            refill.build(SOURCE, SHOTS, bad, DAY)

    def test_statement_title_and_repeated_shot_are_rejected(self):
        with self.assertRaises(ValueError):
            refill.build(SOURCE, SHOTS, draft(title='Two black holes meet'), DAY)
        repeated = draft()
        repeated['scenes'][1]['shot'] = 0
        with self.assertRaises(ValueError):
            refill.build(SOURCE, SHOTS, repeated, DAY)

    def test_textbook_title_and_opening_are_rejected(self):
        for title in ('What is the ionosphere?', 'Why do black holes merge?', 'Can you see a planet cross the sun?'):
            with self.assertRaisesRegex(ValueError, 'textbook'):
                refill.build(SOURCE, SHOTS, draft(title=title), DAY)
        bland = draft()
        bland['scenes'][0]['voice'] = 'This animation shows glowing arcs over Earth. It is a region between space and us.'
        with self.assertRaisesRegex(ValueError, 'first sentence'):
            refill.build(SOURCE, SHOTS, bland, DAY)

    def test_repeated_scene_vague_title_and_stale_news_are_rejected(self):
        twice = draft()
        twice['scenes'][4]['voice'] = twice['scenes'][3]['voice']
        with self.assertRaisesRegex(ValueError, 'repeats'):
            refill.build(SOURCE, SHOTS, twice, DAY)
        with self.assertRaisesRegex(ValueError, 'name the thing'):
            refill.build(SOURCE, SHOTS, draft(title='Is this hiding something in the dark?'), DAY)
        self.assertTrue(refill.STALE_SOURCE.search('The probe will launch soon. It will orbit the Moon.'))
        self.assertFalse(refill.STALE_SOURCE.search('The images show a flare that erupted from the Sun.'))

    def test_talking_head_footage_is_rejected(self):
        report = [{'time': i * 9, 'person': i < 4} for i in range(12)]
        with self.assertRaisesRegex(ValueError, 'people'):
            refill.usable_shots(report)


class Schedule(unittest.TestCase):
    def at(self, hour):
        return dt.datetime(2026, 12, 9, hour, 5, tzinfo=render.THAI_ZONE)

    def test_one_story_per_opened_slot_with_a_gap(self):
        self.assertFalse(render.slot_open({}, 0, self.at(6)))
        self.assertTrue(render.slot_open({}, 0, self.at(7)))
        self.assertFalse(render.slot_open({}, 1, self.at(12)))
        self.assertTrue(render.slot_open({}, 1, self.at(19)))
        self.assertFalse(render.slot_open({'a': self.at(22)}, 2, self.at(23)))
        self.assertFalse(render.slot_open({}, 3, self.at(23)))


class Files(unittest.TestCase):
    def test_append_keeps_existing_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'queue.json'
            path.write_text('[\n  {"tags": ["a", "b"]}\n]\n', encoding='utf-8')
            refill.append_entries(path, [{'id': 2}])
            self.assertIn('{"tags": ["a", "b"]}', path.read_text(encoding='utf-8'))
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))[1], {'id': 2})

    def test_weights_follow_results_within_limits(self):
        results = {str(i): {'category': 'sun', 'views': 5000, 'age_hours': 50} for i in range(10)}
        results.update({'m' + str(i): {'category': 'cosmic-mysteries', 'views': 3, 'age_hours': 50} for i in range(10)})
        weights = refill.category_weights(results)
        self.assertGreater(weights['sun'], refill.CATEGORIES['sun'][0])
        self.assertGreaterEqual(weights['cosmic-mysteries'], 0.6 * refill.CATEGORIES['cosmic-mysteries'][0])

    def test_published_queue_still_validates(self):
        root = Path(refill.__file__).parent
        topics = {t['id']: t for t in json.loads((root / 'catalog.json').read_text(encoding='utf-8'))}
        for plan in json.loads((root / 'reviewed_queue.json').read_text(encoding='utf-8')):
            render.validate_plan(plan, topics[plan['topic_id']], reviewed=True)


if __name__ == '__main__':
    unittest.main()
