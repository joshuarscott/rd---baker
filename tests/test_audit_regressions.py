"""Controlled reproductions for the December audit's acceptance criteria."""

from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
import check_scores
from llm import fidelity, model
from llm.duplicates import find_duplicate
from llm.fact_check import check_report
from llm.incident_timeline import build_prompt, create_timeline
from llm.language import process_post
from llm.missing_details import check_missing_details, read_assessment, request_status
from llm.privacy import redact
from llm.privacy_audit import summarize_privacy_audit
from llm.report_translation import translate_report
from llm.report_writer import check_categories, source_sentences, write_incident
from llm.storage import RUNTIME_FOLDER
from web.features import report_variants, timeline
from web.server import dashboard_data, run_action


def reply(data):
    return SimpleNamespace(response=json.dumps(data))


def post(text, **fields):
    return dict(id=1, text=text, route='incident', kind='request', area='Pine Mall',
                places=['Pine Mall'], need_type='other', duplicate_of=None,
                privacy_audit={'status':'completed', 'removed_by_type':{}}, **fields)


class AuditRegressionTests(unittest.TestCase):
    def test_rd01_rd07_redacts_occurrences_and_preserves_operations(self):
        text = ('my name is lena park. Please bring water to Lincoln School for Lincoln; '
                'he is waiting outside. Contact Faye at 07700 900123. '
                'Drivers need another route. Sector 1234567890. Contact 1234567890.')
        answer = reply(dict(names=['lena park','Lincoln','Faye','Drivers'], phones=[], emails=[], places=['Lincoln School']))
        with patch('llm.privacy.ollama.generate', return_value=answer):
            result = redact(text, include_counts=True)
        self.assertIn('Lincoln School for [NAME]', result['redacted_text'])
        self.assertIn('my name is [NAME].', result['redacted_text'])
        self.assertIn('Drivers need', result['redacted_text'])
        self.assertIn('Sector 1234567890', result['redacted_text'])
        self.assertIn('Contact [PHONE]', result['redacted_text'])
        self.assertNotIn('07700 900123', result['redacted_text'])
        self.assertEqual(result['removed_by_type'], {'names':3, 'phones':2})

    def test_rd01_private_fields_do_not_enter_public_evidence(self):
        text = 'Bring water to Lincoln School for Lincoln; he is waiting outside.'
        with TemporaryDirectory() as directory, ExitStack() as stack:
            path = Path(directory)
            stack.enter_context(patch('main.process_post', return_value={'english':text,'language':'English'}))
            stack.enter_context(patch('llm.privacy.ollama.generate', return_value=reply(dict(names=['Lincoln'],phones=[],emails=[],places=['Lincoln School']))))
            stack.enter_context(patch('main.triage_post', return_value={'route':'incident','place':'Lincoln School'}))
            stack.enter_context(patch('main.sort_post', return_value={}))
            stack.enter_context(patch('main.extract_details', return_value={}))
            stack.enter_context(patch('main.write_incident', side_effect=lambda area,texts:{'needs':texts}))
            main.ingest([main.message_record(dict(message=text, sender='PRIVATE'))], path)
            data = dashboard_data(path)
            report = (path/'report.txt').read_text()
            self.assertIn('Lincoln School for [NAME]', report)
            self.assertIn('Lincoln School for [NAME]', data['incidents'][0]['timeline'][0]['text'])
            self.assertNotIn('PRIVATE', json.dumps(data))
            self.assertEqual(data['privacy_audit']['removed_by_type'], {'names':1})

    def test_rd02_failure_has_private_recoverable_original(self):
        with TemporaryDirectory() as directory, patch('main.process_post', side_effect=ConnectionError('down')):
            path = Path(directory)
            saved, = main.ingest([main.message_record('PRIVATE ORIGINAL')], path)
            self.assertEqual(saved['_private_original'], 'PRIVATE ORIGINAL')
            self.assertEqual(saved['route'], 'processing_error')
            self.assertEqual(main.read_posts(path)[0]['_private_original'], 'PRIVATE ORIGINAL')
            self.assertNotIn('PRIVATE ORIGINAL', json.dumps(dashboard_data(path)))
            self.assertNotIn('PRIVATE ORIGINAL', (path/'report.txt').read_text() + (path/'side_note.txt').read_text())
            self.assertEqual((path/'posts.json').stat().st_mode & 0o777, 0o600)

    def test_rd02_private_retry_keeps_id_and_metadata(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)
            record=main.message_record(dict(message='PRIVATE RETRY',sender='PRIVATE SENDER',time='2027-01-01'))
            with patch('main.process_post',side_effect=ConnectionError('down')):
                main.ingest([record],path)
            with patch('main.process_post',return_value={'english':'SAFE','language':'English'}), patch('main.redact',return_value={'redacted_text':'SAFE','removed_by_type':{}}), patch('main.triage_post',return_value={'route':'unusual'}):
                updated=main.retry_saved_post(1,path)
            self.assertEqual((updated['id'],updated['sender'],updated['time']),(1,'PRIVATE SENDER','2027-01-01'))
            self.assertNotIn('_private_original',updated)
            self.assertEqual(len(main.read_posts(path)),1)

    def test_rd02_checkpoint_survives_unexpected_processing_exception(self):
        with TemporaryDirectory() as directory, patch('main.process_post', side_effect=RuntimeError('crash')):
            path = Path(directory)
            with self.assertRaises(RuntimeError):
                main.ingest([main.message_record('RECOVERABLE')], path)
            self.assertEqual(main.read_posts(path)[0]['_private_original'], 'RECOVERABLE')

    def test_rd03_independent_writer_gets_busy_then_can_retry(self):
        program = '''
import pathlib, sys, time
import main
from unittest.mock import patch
path = pathlib.Path(sys.argv[1])
def process(text):
    if len(sys.argv) > 2:
        (path/'entered').write_text('ready')
        time.sleep(1)
    return {'english':text, 'language':'English'}
try:
    with patch('main.process_post', side_effect=process), patch('main.redact', return_value={'redacted_text':'SAFE', 'removed_by_type':{}}), patch('main.triage_post', return_value={'route':'unusual'}):
        saved, = main.ingest([main.message_record('SAFE')], path)
        print(saved['id'])
except BlockingIOError:
    print('busy')
    sys.exit(2)
'''
        with TemporaryDirectory() as directory:
            first = subprocess.Popen([sys.executable,'-c',program,directory,'hold'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(100):
                    if (Path(directory)/'entered').exists(): break
                    time.sleep(.02)
                self.assertTrue((Path(directory)/'entered').exists())
                second = subprocess.run([sys.executable,'-c',program,directory], capture_output=True, text=True, timeout=5)
                self.assertEqual((second.returncode, second.stdout.strip()), (2,'busy'), second.stderr)
                stdout, stderr = first.communicate(timeout=5)
                self.assertEqual((first.returncode, stdout.strip()), (0,'1'), stderr)
                retry = subprocess.run([sys.executable,'-c',program,directory], capture_output=True, text=True, timeout=5)
                self.assertEqual((retry.returncode,retry.stdout.strip()), (0,'2'), retry.stderr)
                self.assertEqual([p['id'] for p in main.read_posts(Path(directory))], [1,2])
            finally:
                if first.poll() is None: first.kill()
                first.communicate()

    def test_rd04_defaults_and_generated_artifacts_are_ignored(self):
        root = Path(main.__file__).parent
        self.assertEqual(RUNTIME_FOLDER, root/'data')
        paths = ['data/posts.json','data/report.txt','data/report.urdu.html']
        for path in paths:
            result = subprocess.run(['git','check-ignore',path], cwd=root, capture_output=True)
            self.assertEqual(result.returncode, 0, path)

    def test_rd05_added_or_rebound_translation_facts_rejected(self):
        source = 'Necesitamos 5 mantas en Pine Mall.'
        for english in ('We need 5 blankets and 20 tents at Pine Mall.', 'We need 5 tents at Pine Mall.'):
            with self.subTest(english=english), patch('llm.language.ollama.generate', return_value=reply({'language':'Spanish','english':english})), patch('llm.fidelity.english_reference',return_value={'language':'Spanish','english':'We need 5 blankets at Pine Mall.'}):
                with self.assertRaises(ValueError): process_post(source)
        with patch('llm.fidelity.english_reference',return_value={'language':'Spanish','english':'We need water now.'}), patch('llm.fidelity.model.generate',return_value=reply({'post_ids':[]})):
            self.assertFalse(fidelity.equivalent('Necesitamos agua ahora.', 'We can offer water later.', 'Spanish','English'))

    def test_rd06_labels_and_complete_cause_are_grounded(self):
        sentences = ['Cedar Bridge is down after the flood.', 'We need a detour because the crossing is blocked.', 'Cedar Bridge washed out in the flood.']
        section = check_categories({'needs':[sentences[0]],'damage':[]}, sentences)
        self.assertIn(sentences[1], section['needs'])
        self.assertIn(sentences[2], section['damage'])
        self.assertNotIn(sentences[0], section['needs'])
        denied = 'The bridge is not damaged.'
        result = check_categories({'needs':['We need water.'],'damage':[denied]}, [denied,'We need water.'])
        self.assertEqual(result['damage'], [])
        cause = 'A burst water main opened a sinkhole on Willow Street.'
        section = check_categories({'needs':[],'damage':['The road is blocked.']}, [cause,'The road is blocked.'])
        self.assertIn(cause, section['damage'])

    def test_rd06_category_cues_do_not_discard_other_valid_wording(self):
        need='Residents lack bedding at Oak Hall.'
        damage='A tree fell on a parked car.'
        offer='Surplus cots are ready for pickup at Oak Hall.'
        selected={'needs':[need],'damage':[damage],'offers':[offer]}
        self.assertEqual(check_categories(selected.copy(),[need,damage,offer]),selected)

    def test_rd15_absence_of_injuries_is_not_an_offer(self):
        source='Nobody was in the car.'
        section=check_categories({'needs':[],'damage':[],'offers':[source]},[source])
        self.assertEqual(section['offers'],[])
        unavailable='No water is available at Oak Hall.'
        section=check_categories({'needs':[unavailable],'damage':[],'offers':[unavailable]},[unavailable])
        self.assertEqual(section['offers'],[])
        self.assertEqual(section['needs'],[unavailable])

    def test_rd06_blanket_need_is_not_repeated_as_damage(self):
        texts=['Maple Shelter needs 25 blankets because its heater stopped working.',
               'The heater failed at Maple Shelter. Please deliver 25 blankets.',
               'The heat is out at Maple Shelter and staff are asking for 25 blankets.']
        sentences=source_sentences(texts)
        answer={'needs':[sentences.index('Maple Shelter needs 25 blankets')+1],
                'damage':[sentences.index('its heater stopped working.')+1], 'offers':[]}
        with patch('llm.report_writer.ollama.generate',return_value=reply(answer)):
            section=write_incident('MAPLE SHELTER',texts)
        self.assertEqual(section['needs'],['Maple Shelter needs 25 blankets'])
        self.assertTrue(section['damage'])
        self.assertNotIn('blankets',' '.join(section['damage']))
        self.assertIn('heater',' '.join(section['damage']))

    def test_rd09_question_does_not_support_assertion(self):
        with patch('llm.fact_check.ollama.generate') as generate:
            result = check_report('The clinic is open.', [{'id':1,'text':'The clinic is open?'}])
        self.assertEqual(result['claims'][0]['status'], 'not_found')
        generate.assert_not_called()

    def test_rd09_checks_paraphrase_after_exact_match(self):
        with patch('llm.fact_check.ollama.generate', return_value=reply({'post_ids':[2]})):
            result = check_report('Families in Jacmel need blankets.', [
                {'id':1,'text':'Families in Jacmel need blankets.'},
                {'id':2,'text':'Blankets are needed by families in Jacmel.'}])
        self.assertEqual(result['claims'][0]['post_ids'], [1,2])

    def test_rd09_number_words_cannot_be_inflated(self):
        with patch('llm.fact_check.ollama.generate') as generate:
            result = check_report('Four hundred families need water.', [{'id':1,'text':'Forty families need water.'}])
        self.assertEqual(result['claims'][0]['status'], 'not_found')
        generate.assert_not_called()

    def test_rd10_report_prefix_is_a_message(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()), ExitStack() as stack:
            stack.enter_context(patch('builtins.input', side_effect=['Report of a washed-out bridge at River Road.','quit']))
            stack.enter_context(patch('main.process_post', side_effect=ConnectionError('down')))
            path = Path(directory)
            main.run_interactive(path)
            self.assertEqual(main.read_posts(path)[0]['id'], 1)

    def test_rd11_each_partial_stage_is_flagged(self):
        for stage, label in [('sort_post','sorting'),('extract_details','detail extraction'),('find_duplicate','incident matching')]:
            with self.subTest(stage=stage), TemporaryDirectory() as directory, ExitStack() as stack:
                stack.enter_context(patch('main.process_post',return_value={'english':'We need water.','language':'English'}))
                stack.enter_context(patch('main.redact',return_value={'redacted_text':'We need water.','removed_by_type':{}}))
                stack.enter_context(patch('main.triage_post',return_value={'route':'incident','place':''}))
                for name in ('sort_post','extract_details','find_duplicate'):
                    stack.enter_context(patch('main.'+name, side_effect=ValueError('failed') if name==stage else None, return_value={}))
                stack.enter_context(patch('main.write_incident',return_value={'needs':['We need water.']}))
                path = Path(directory)
                saved, = main.ingest([main.message_record('We need water.')],path)
                self.assertIn(label,saved['processing_warnings'])
                self.assertIn(label,(path/'side_note.txt').read_text())
                self.assertNotIn('No messages flagged',(path/'side_note.txt').read_text())

    def test_rd11_report_selection_failure_has_review_note(self):
        with TemporaryDirectory() as directory, patch('main.write_incident',side_effect=ValueError('failed')):
            path=Path(directory)
            (path/'posts.json').write_text(json.dumps([post('We need water.')]))
            main.build_report(path)
            self.assertIn('Report selection incomplete',(path/'side_note.txt').read_text())
            self.assertNotIn('No messages flagged',(path/'side_note.txt').read_text())

    def test_rd12_score_wrapper_fails_failed_or_missing_summary(self):
        for summary, expected in [('Score: 39 of 40',1),('Score: 40 of 40',0),('Could not run',1)]:
            with self.subTest(summary=summary), patch('score.main',side_effect=lambda:print(summary)), redirect_stdout(StringIO()):
                self.assertEqual(check_scores.main(),expected)

    def test_rd12_language_gate_accepts_95_percent_only(self):
        cases=[('language','Score: 38 of 40',0),('language','Score: 37 of 40',1),
               ('language','Score: 39 of 40',0),('privacy','Score: 38 of 40',1),
               ('language','Score: 0 of 0',1),('language','No score',1)]
        for tool,summary,expected in cases:
            with self.subTest(tool=tool,summary=summary), patch.object(sys,'argv',['check_scores.py',tool]), patch('score.main',side_effect=lambda:print(summary)), redirect_stdout(StringIO()):
                self.assertEqual(check_scores.main(),expected)

    def test_rd13_stairwells_separate_and_explicit_alias_compared(self):
        original=post('10 people trapped under the east stairwell at Pine Mall.', need_types=['rescue'])
        with patch('llm.duplicates.relationship',return_value='distinct') as compare:
            self.assertEqual(find_duplicate('10 people trapped under the west stairwell at Pine Mall.','rescue','request',['Pine Mall'],[original]),{'duplicate_of':None})
            compare.assert_called()
        original=post('The roof collapsed at Lake School, also called Marin Elementary School.')
        original['places']=['Lake School','Marin Elementary School']
        with patch('llm.duplicates.relationship',return_value='match') as compare:
            self.assertEqual(find_duplicate('A roof collapsed at Marin Elementary School.','rescue','report',['Marin Elementary School'],[original]),{'duplicate_of':1})
            compare.assert_called()

    def test_rd13_broader_match_checks_earliest_evidence_too(self):
        first=post('The river overtopped and the second floor flooded. Families waited on roofs.')
        first.update(places=['Westbank River','second floor','roofs'])
        second=post('Floodwater reached second-floor windows at Riverbend. Families waited on rooftops.')
        second.update(id=2,duplicate_of=1,places=['Riverbend'])
        text='The levee overtopped below Old Mill. The second floor flooded and people waited on roofs.'
        with patch('llm.duplicates.relationship',side_effect=lambda earlier,new: 'match' if earlier==first['text'] else 'uncertain') as compare:
            result=find_duplicate(text,'other','request',['Old Mill'],[first,second])
        self.assertEqual(result,{'duplicate_of':1})
        self.assertIn(first['text'],[call.args[0] for call in compare.call_args_list])

    def test_rd13_reconciles_only_pairwise_corroborated_fragments(self):
        from llm.duplicates import resolve_matches, incident_root
        first=post('5 people trapped at Pine Mall and need water.')
        second=post('5 of us cannot leave Pine Mall. We need drinking water.')
        second['id']=2
        with patch('llm.duplicates.relationship',return_value='match') as compare:
            result=resolve_matches([1,2],[first,second])
            self.assertEqual(result,{'duplicate_of':1,'merge_roots':[2]})
            compare.assert_called_once()
        current=post('We are the same trapped group.')
        current.update(id=3,**result)
        main.reconcile_groups([first,second],current)
        self.assertEqual(second['duplicate_of'],1)
        self.assertEqual(incident_root(current,{1:first,2:second,3:current}),1)
        self.assertEqual(sum(len(groups) for groups in main.group_by_area([first,second,current]).values()),1)
        with patch('llm.duplicates.relationship',return_value='distinct'):
            self.assertEqual(resolve_matches([1,2],[first,second]),{'duplicate_of':None})

    def test_rd05_injury_and_beneficiary_units_cannot_disappear(self):
        with patch('llm.fidelity.english_reference') as reference:
            self.assertFalse(fidelity.equivalent('Gen 8 moun ki blese toupre mache a.','There are 8 people near the market.','Haitian Creole','English'))
            self.assertFalse(fidelity.equivalent('Nou se 40 fanmi nan Carrefour.','We are 40 family members at Carrefour.','Haitian Creole','English'))
            reference.assert_not_called()

    def test_rd14_valid_french_terms_and_english_synonyms_survive(self):
        source='Il faut 25 couvertures à Maple Shelter. Le chauffage est en panne.'
        target='We need 25 blankets at Maple Shelter. The heating is broken.'
        with patch('llm.fidelity.english_reference',return_value={'language':'French','english':'It is necessary 25 covers at Maple Shelter. The heating is out of order.'}) as generate:
            self.assertTrue(fidelity.equivalent(source,target,'French','English'))
            # Every source token is accounted for by the bilingual dictionary;
            # the short operational statement needs no fallible second reading.
            generate.assert_not_called()
        self.assertEqual(fidelity.canonical('40 people are stuck.','English')[0],fidelity.canonical('40 people are trapped.','English')[0])

    def test_rd14_rejects_swaps_prohibitions_untranslated_and_meaning_changes(self):
        cases=[('Deliver 2 bottles at 6 pm.','Entregar 6 botellas a las 2 pm.','Spanish'),
               ('Do not deliver food to Pine Mall.','Livre manje nan Pine Mall.','Haitian Creole'),
               ('We need water at Pine Mall.','We need water at Pine Mall.','Spanish'),
               ('We need blankets and water by noon.','ہمیں پٹیاں اور پانی شام تک چاہیے۔','Urdu')]
        with patch('llm.fidelity.model.generate',return_value=reply({'equivalent':True})) as verifier:
            for source,target,language in cases:
                self.assertFalse(fidelity.equivalent(source,target,'English',language))
            verifier.assert_not_called()
        with patch('llm.fidelity.english_reference',return_value={'language':'Spanish','english':'Send six blankets by noon.'}):
            self.assertFalse(fidelity.equivalent('Send two blankets by noon.','Envía seis mantas al mediodía.','English','Spanish'))

    def test_rd05_causal_direction_cannot_be_reversed(self):
        source='سیلاب کی وجہ سے 3 سڑکیں بند ہیں۔'
        with patch('llm.fidelity.english_reference') as reference:
            self.assertFalse(fidelity.equivalent(source,'Floods are closed because of 3 roads.','Urdu','English'))
            reference.assert_not_called()
        target='3 roads are closed because of the flood.'
        with patch('llm.fidelity.english_reference',return_value={'language':'Urdu','english':target}):
            self.assertTrue(fidelity.equivalent(source,target,'Urdu','English'))

    def test_rd05_valid_question_survives_translation(self):
        source='Èske gen yon doktè ki disponib nan Delmas 60?'
        target='Is there a doctor available in Delmas 60?'
        with patch('llm.language.ollama.generate',return_value=reply({'language':'Haitian Creole','english':target})), patch('llm.fidelity.english_reference',return_value={'english':'Is there a doctor available at Delmas 60?'}):
            self.assertEqual(process_post(source)['english'],target)
        with patch('llm.fidelity.english_reference',return_value={'english':target}), patch('llm.fidelity.model.generate',return_value=reply({'post_ids':[]})):
            self.assertFalse(fidelity.equivalent(source,'There is a doctor available in Delmas 60.','Haitian Creole','English'))

    def test_rd05_missing_supply_cannot_gain_a_positive_assertion(self):
        with patch('llm.fidelity.english_reference') as reader:
            self.assertFalse(fidelity.equivalent('Nou pa gen manje.','We do not have food, but we have food at home.','Haitian Creole','English'))
            reader.assert_not_called()
        self.assertFalse(fidelity.contradicts_absence('No water at Oak Hall.','There is no water at Oak Hall.'))
        self.assertTrue(fidelity.contradicts_absence('No water at Oak Hall.','There is water at Oak Hall.'))
        self.assertFalse(fidelity.contradicts_absence('We have no water.','ہمارے پاس پانی نہیں ہے۔'))

    def test_rd05_name_anchors_come_only_from_the_source(self):
        source='Nou nan Oak Hall.'
        self.assertEqual(fidelity.named_anchors(source,'We are in Oak Hall near Pine Mall.'),('Oak','Hall'))
        with patch('llm.fidelity.english_reference') as reader:
            self.assertFalse(fidelity.equivalent(source,'We are waiting.','Haitian Creole','English',names=('Oak',)))
            reader.assert_not_called()
        self.assertIn('RDA',fidelity.named_anchors('RDA (Relief Desk Agency) needs food.',''))

    def test_rd05_retry_cannot_change_source_language_to_english(self):
        source='Il faut 5 couvertures.'
        first=reply({'language':'French','english':'We need 8 blankets.'})
        second=reply({'language':'English','english':'We need 5 blankets.'})
        with patch('llm.language.ollama.generate',side_effect=[first,second]):
            result=process_post(source)
        self.assertEqual(result,{'language':'French','english':'We need 5 blankets.','translated':True})

    def test_rd05_causal_paraphrase_preserves_roles(self):
        first='The reason for 4 roads being closed is because of the storm.'
        second='The reason for 4 roads being closed is the storm.'
        self.assertEqual(fidelity.canonical(first,'English')[0],fidelity.canonical(second,'English')[0])
        self.assertNotEqual(fidelity.canonical(first,'English')[0],fidelity.canonical('The reason for the storm is 4 closed roads.','English')[0])

    def test_rd14_french_infinitive_preserves_prohibition(self):
        source='Do not deliver food to Pine Mall.'
        with patch('llm.fidelity.english_reference',return_value={'language':'French','english':source}):
            self.assertTrue(fidelity.equivalent(source,'Ne pas livrer de nourriture à Pine Mall.','English','French'))
        with patch('llm.fidelity.english_reference') as reference:
            self.assertFalse(fidelity.equivalent('We do not need 5 blankets.','Necesitamos 5 mantas.','English','Spanish'))
            reference.assert_not_called()

    def test_rd15_mixed_request_and_offer_get_both_labels(self):
        need='We need 5 blankets at Pine Mall by noon.'
        offer='We can offer 20 bottles of water.'
        section=check_categories({'needs':[need],'damage':[]},[need,offer])
        self.assertEqual(section['needs'],[need])
        self.assertEqual(section['offers'],[offer])

    def test_rd16_current_conditional_closed_and_event_deadline(self):
        for text in ['Please send 5 blankets if power goes out. This is a drill.','Please send water. The request was cancelled.']:
            with patch('llm.missing_details.ollama.chat') as chat:
                self.assertIn('no current request',check_missing_details(post(text)))
                chat.assert_not_called()
        supplies,deadline=read_assessment(json.dumps({'supplies':[],'needed_by':'before the storm'}),
            'We need a generator at Pine Mall before the storm hits.',needs=['generator'])
        self.assertEqual(supplies,{'generator':''})
        self.assertEqual(deadline,'before the storm hits')

    def test_rd16_repair_service_does_not_request_equipment_quantity(self):
        text='Please repair the generator at Pine Mall by noon.'
        for supplies in ([],[{'item':'generator','quantity':''}]):
            actual,deadline=read_assessment(json.dumps({'supplies':supplies,'needed_by':'by noon'}),text,needs=['repair the generator'])
            self.assertEqual(actual,{})
            self.assertEqual(deadline,'by noon')

    def test_rd16_service_modifiers_do_not_hide_physical_equipment(self):
        for item in ('repair kits','rescue boats','drive belts'):
            text=f'Please send {item} to Pine Mall by noon.'
            supplies,_=read_assessment(json.dumps({'supplies':[],'needed_by':'by noon'}),text,needs=[item])
            self.assertEqual(supplies,{item:''})

    def test_rd08_english_landmark_description_cannot_be_mislabeled(self):
        text='In the lowlands downstream from the mill, the river overtopped. Send boats for families on their roofs.'
        with patch('llm.language.ollama.generate',return_value=reply({'language':'Haitian Creole','english':text})):
            self.assertEqual(process_post(text),{'language':'English','english':text,'translated':False})

    def test_rd17_legacy_details_hidden_and_unknown_area_agrees(self):
        old=post('Please send water. Pine Clinic is closed.')
        old.update(area='',places=['Pine Clinic'])
        old.pop('privacy_audit')
        self.assertIsNone(request_status(old))
        self.assertIsNone(timeline([old],lambda p:'request')[0]['details_check'])
        with TemporaryDirectory() as directory:
            path=Path(directory)
            (path/'posts.json').write_text(json.dumps([old]))
            data=dashboard_data(path)
            self.assertEqual(data['incidents'][0]['area'],'Place not given')
            with self.assertRaises(ValueError): run_action('check-details',{'message_id':1},path,False)
        with self.assertRaises(ValueError): check_missing_details(old)

    def test_rd18_incomplete_audits_and_malformed_logs(self):
        audits=[{'status':'completed'}, {'status':'completed','removed_by_type':{'names':0,'unknown':5}},
                {'status':'completed','removed_by_type':{'phones':-1,'names':True}},
                {'status':'completed','removed_by_type':{'emails':2}}]
        summary=summarize_privacy_audit([dict(id=i,privacy_audit=a) for i,a in enumerate(audits,1)])
        self.assertEqual((summary['items_hidden'],summary['messages_redacted']),(2,1))
        with TemporaryDirectory() as directory:
            path=Path(directory)
            for invalid in ({'posts':[]},[None],[{'id':'1'}],[{'id':1},{'id':1}]):
                (path/'posts.json').write_text(json.dumps(invalid))
                with self.assertRaises(ValueError): main.read_posts(path)

    def test_rd19_archive_uses_source_records_and_sorts_offsets(self):
        cases=[{'id':2,'source':'event alpha','date':'2020-01-01T01:00:00Z','report':'SECOND'},
               {'id':1,'source':'event alpha','date':'2020-01-01T02:00:00+02:00','report':'FIRST'}]
        events=create_timeline(build_prompt(cases),1)
        self.assertEqual([p['id'] for p in events[0]['reports']],[1,2])
        self.assertEqual(events[0]['reports'][0]['report'],'FIRST')

    def test_rd20_content_freshness_and_fallback_can_retry(self):
        with TemporaryDirectory() as directory, patch('main.translate_report',return_value='BORRADOR\nSource\n  - [Traducción no disponible, revisar el texto en inglés] We need water.\n'):
            path=Path(directory)
            source='DRAFT\n\nPINE MALL\nIncident (1 message: #1)\nNeeds: We need water.\n'
            main.write_file(path/'report.txt',source)
            main.save_localized_report(source,'spanish',path)
            main.write_file(path/'report.txt',source)
            self.assertIn('spanish',report_variants(path,source,False))
            self.assertTrue(dashboard_data(path)['translation_review']['spanish'])
            changed=source.replace('water','food')
            self.assertNotIn('spanish',report_variants(path,changed,False))

    def test_rd23_model_timeout_is_finite_and_transport_closes(self):
        fake=SimpleNamespace(generate=lambda **k: (_ for _ in ()).throw(ConnectionError('stalled')), _client=SimpleNamespace(close=lambda:None))
        with patch('llm.model.ollama.Client',return_value=fake) as client:
            with self.assertRaises(ConnectionError): model.generate(model='llama3.2',prompt='test')
        timeout=client.call_args.kwargs['timeout']
        self.assertGreater(timeout.read,0)
        self.assertLessEqual(timeout.read,30)
        with model.action_deadline(-1), self.assertRaisesRegex(ValueError,'timed out'):
            model.generate(model='llama3.2',prompt='test')
