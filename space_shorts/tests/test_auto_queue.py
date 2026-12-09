import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import refill  # noqa: E402
import render  # noqa: E402

SOURCE = {'nasa_id': 'X 1', 'title': 'Black Hole Simulation', 'category': 'cosmic-mysteries',
          'page': 'https://images.nasa.gov/details/X%201', 'credit': 'NASA/GSFC', 'label': 'NASA',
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
        report = [{'time': i * 9, 'person': i < 7} for i in range(12)]
        with self.assertRaisesRegex(ValueError, 'people'):
            refill.usable_shots(report)


class Schedule(unittest.TestCase):
    def at(self, hour, minute=7, day=9):
        return dt.datetime(2026, 12, day, hour, minute, tzinfo=render.THAI_ZONE)

    def test_fifteen_slots_a_day_never_closer_than_the_gap(self):
        minutes = [h * 60 + m for h, m in render.PUBLISH_SLOTS]
        self.assertEqual(len(minutes), render.DAILY_LIMIT)
        self.assertEqual(minutes, sorted(minutes))
        self.assertGreaterEqual(min(b - a for a, b in zip(minutes, minutes[1:] + [minutes[0] + 1440])) * 60,
                                render.MIN_GAP.total_seconds() + 300)

    def test_a_full_day_publishes_once_per_slot(self):
        used, count = {}, 0
        for tick in range(48):
            now = self.at(tick // 2, 7 + 30 * (tick % 2))
            if render.slot_open(used, count, now):
                used[str(tick)], count = now, count + 1
        self.assertEqual(count, 15)

    def test_missed_slots_are_skipped_not_made_up(self):
        old = {'a': self.at(23, day=7)}
        self.assertTrue(render.slot_open(old, 0, self.at(11)))
        self.assertFalse(render.slot_open({'b': self.at(11)}, 1, self.at(11, 37)))
        self.assertFalse(render.slot_open(old, 0, self.at(12, 50)))
        self.assertTrue(render.slot_open(old, 0, self.at(0, 37)))
        self.assertFalse(render.slot_open({'b': self.at(10, 30)}, 1, self.at(11, 7)))
        self.assertFalse(render.slot_open(old, 15, self.at(23)))


class UploadLimit(unittest.TestCase):
    def test_extra_uploads_rest_for_a_day_after_a_refusal(self):
        now = dt.datetime(2026, 12, 9, 12, 7, tzinfo=render.THAI_ZONE)
        self.assertFalse(render.upload_blocked(9, False))
        self.assertTrue(render.upload_blocked(10, False))
        self.assertFalse(render.upload_blocked(10, True))
        self.assertTrue(render.upload_blocked(15, True))
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(render, 'EXTRAS_PAUSE', Path(folder) / 'e.txt'), \
                mock.patch.dict('os.environ', {'GITHUB_OUTPUT': str(Path(folder) / 'out')}):
            self.assertTrue(render.extras_open(now))
            render.mark_pause(render.EXTRAS_PAUSE, now + render.EXTRAS_RETRY)
            self.assertFalse(render.extras_open(now + dt.timedelta(hours=23)))
            self.assertTrue(render.extras_open(now + dt.timedelta(hours=24)))

    def test_only_the_channel_limit_is_treated_as_a_limit(self):
        self.assertTrue(render.limit_hit(render.UploadRejected(403, ['uploadLimitExceeded']), 3))
        self.assertTrue(render.limit_hit(render.UploadRejected(400, []), 10))
        self.assertFalse(render.limit_hit(render.UploadRejected(400, []), 4))
        self.assertFalse(render.limit_hit(render.UploadRejected(400, ['invalidTitle']), 12))


class Screening(unittest.TestCase):
    def test_only_readable_writing_counts(self):
        box = lambda height: [[0, 0], [90, 0], [90, height], [0, height]]
        self.assertTrue(refill.screen.readable([(box(40), 'MARS ROVER', 0.9)], 640))
        self.assertFalse(refill.screen.readable([(box(9), '12:00:31', 0.9)], 640))
        self.assertFalse(refill.screen.readable([(box(40), 'ol', 0.9), (box(40), 'WXYZ', 0.3)], 640))
        self.assertFalse(refill.screen.readable(None, 640))

    def test_library_text_gates_and_credit(self):
        item = {'key': 'eso:x', 'title': 'Artist animation of a supernova', 'description': '<p>' + 'A star explodes. ' * 50,
                'raw': 'ESO/M. Kornmesser', 'page': 'https://www.eso.org/public/videos/x/', 'label': 'ESO',
                'credit': 'ESO/M. Kornmesser (CC BY 4.0, cropped and edited)', 'files': ['https://cdn.eso.org/videos/a.mp4']}
        known = {'sources': set(), 'titles': []}
        self.assertEqual(refill.candidate(item, known)['nasa_id'], 'eso:x')
        self.assertIsNone(refill.candidate(item, {'sources': {'eso:x'}, 'titles': []}))
        self.assertIsNone(refill.candidate({**item, 'title': 'ESOcast 12: a supernova'}, known))
        self.assertIsNone(refill.candidate({**item, 'description': 'Too short.'}, known))


class FollowUps(unittest.TestCase):
    def test_ideas_are_tied_to_a_winner_and_cached_for_the_day(self):
        results = {str(i): {'title': f'Story {i}', 'views': 1000 - i, 'category': 'sun', 'age_hours': 50}
                   for i in range(12)}
        answer = {'insight': 'x', 'followups': [
            {'query': 'mars storm', 'category': 'solar-system', 'from': 'Story 0'},
            {'query': 'a loser', 'category': 'solar-system', 'from': 'Story 11'},
            {'query': 'bad', 'category': 'cooking', 'from': 'Story 1'}]}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(refill, 'FOLLOWUPS', Path(folder) / 'f.json'), \
                mock.patch.object(refill, 'ask', return_value=answer) as ask:
            self.assertEqual([i['query'] for i in refill.follow_ups(results, DAY)], ['mars storm'])
            self.assertEqual(len(refill.follow_ups(results, DAY)), 1)
            self.assertEqual(ask.call_count, 1)


class Usage(unittest.TestCase):
    def test_neurons_are_priced_per_step(self):
        with mock.patch.dict(refill.calls, clear=True):
            refill.spend('vision', {'prompt_tokens': 1_000_000, 'completion_tokens': 0})
            refill.spend('script', {'prompt_tokens': 0, 'completion_tokens': 1000})
            refill.spend('script', None)
            self.assertAlmostEqual(refill.neurons(), 9091 + 27.273)
            self.assertEqual(refill.calls['script'][0], 2)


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
