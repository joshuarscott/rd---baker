"""Full intake acceptance for both phases, using the actual local model."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import main

ROOT = Path(__file__).resolve().parents[1]
PHASE2_GROUPS = [
    [1,5,8,12,15,19,22,25,29,32,35,38,40,43,45,48,49,50,51,52],
    [2,6,9,13,16,20,23,26,30,33,37,39,42,44,47],
    [3,7,10,14,17,21,24,28,31,34], [4], [11], [27], [41],
]
PHASE3_GROUPS = [list(range(1,21)), list(range(21,36)), list(range(36,46)), [46], [47], [48], [49]]


def memberships(posts):
    return sorted(sorted(post['id'] for post in members)
                  for incidents in main.group_by_area(posts).values() for members in incidents)


@unittest.skipUnless(os.environ.get('RELIEFDESK_LIVE_TEST') == '1', 'requires local Ollama llama3.2')
class FullFixtureTests(unittest.TestCase):
    def run_fixture(self, fixture, expected, unusual, review):
        records = json.loads(fixture.read_text())
        with TemporaryDirectory() as directory:
            path = Path(directory)
            def inputs():
                for index,record in enumerate(records,1):
                    yield main.message_record(record)
                    if os.environ.get('RELIEFDESK_TEST_OUTPUT') and index % 5 == 0:
                        print(f"{fixture.stem}: processed {index}/52",flush=True)
            posts = main.ingest(inputs(), path)
            self.assertEqual([post['id'] for post in posts], list(range(1,53)))
            for post, record in zip(posts, records):
                for key in ('sender', 'time', 'location'):
                    self.assertEqual(post[key], record.get(key))
            if os.environ.get('RELIEFDESK_TEST_OUTPUT'):
                output=Path(os.environ['RELIEFDESK_TEST_OUTPUT'])/fixture.stem
                output.mkdir(parents=True,exist_ok=True)
                for name in ('posts.json','report.txt','side_note.txt'):
                    main.write_file(output/name,(path/name).read_text())
            self.assertEqual(memberships(posts), sorted(expected))
            self.assertEqual([p['id'] for p in posts if p['route'] == 'unusual'], unusual)
            self.assertEqual([p['id'] for p in posts if p['route'] == 'review'], review)
            self.assertFalse([p['id'] for p in posts if p['route'] == 'processing_error'])
            return posts, (path / 'report.txt').read_text(), (path / 'side_note.txt').read_text()

    def test_phase2_exact_membership_and_evidence(self):
        posts, report, note = self.run_fixture(ROOT / 'data/phase2_test.json', PHASE2_GROUPS, [18,36], [46])
        self.check_phase2_evidence(posts,report,note)

    def check_phase2_evidence(self,posts,report,note):
        self.assertEqual(posts[34]['language'], 'English')
        self.assertEqual(posts[42]['language'], 'English')
        self.assertIn('PLACE NOT GIVEN', report)
        self.assertIn('detour', report.casefold())
        cedar=report.split('\nCEDAR BRIDGE\n',1)[1].split('\n\n',1)[0].casefold()
        self.assertRegex(cedar,r'washed (?:out|away)|swept away')
        self.assertIn('flood',cedar)
        self.assertNotIn('Offers: Nobody was in the car.',report)
        maple=report.split('\nMAPLE SHELTER\n',1)[1].split('\n\n',1)[0]
        self.assertIn('Needs: ',maple)
        self.assertEqual(maple.count('25 blankets'),1)
        self.assertNotIn('blankets', '\n'.join(line for line in maple.splitlines() if line.startswith('Damage:')))
        for value in ('Alex Rivera', 'Morgan Lee', '555-0184', '555-0189', 'alex.rivera@example.com', 'morgan.lee@example.com'):
            self.assertNotIn(value, report + note)

    def test_phase3_exact_membership_and_evidence(self):
        _, report, _ = self.run_fixture(ROOT / 'tests/fixtures/phase3_grouping.json', PHASE3_GROUPS, [50,51], [52])
        self.assertIn('sinkhole', report.casefold())
        self.assertIn('water main', report.casefold())
        self.assertIn('20 sealed cases', report)
        self.assertNotIn('\nMILL\n', report)
