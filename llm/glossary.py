"""Relief vocabulary that helps the small local model avoid false friends."""

# Supply only terms present in the message, so unrelated languages and examples
# do not distract the small local model.
TERMS = {
    'nou gen':'we have', 'nou se':'we are', 'nou bezwen':'we need',
    'nou ka pote':'we can bring', 'sant sekou':'rescue center', 'bezwen':'need',
    'klinik':'clinic', 'pa gen anyen':'have nothing', 'nap tann nou':'we are waiting for you',
    'mwen':'I', 'nou ye':'we are located', 'sil te pl':'please',
    'plizie ti abri':'several small shelters',
    'nou pa gen':'we do not have', 'pa gen':'do not have / no', 'pagen':'do not have / no',
    'gen':'there are', 'timoun':'children', 'moun':'people', 'fanmi':'families (a count of families, not family members or people)',
    'ki blese':'who are injured', 'toupre mache a':'near the market',
    'nan lekòl la':'in the school', 'ap tann èd':'waiting for help, not hungry',
    'medikaman':'medicine', 'plis':'more', 'manje':'food', 'pou':'for', 'nan':'in / at', 'dlo potab':'drinking water',
    'dlo':'water', 'dra':'blankets', 'sekou':'rescue', 'kay':'house / at the house of',
    'wout':'road', 'rout':'road', 'ki mennen':'leading to', 'bloke':'blocked',
    'apre lapli a':'after the rain', 'lapli':'rain, not cloth',
    'mwen ta renmen konnen':'I would like to know', 'kile':'when', 'kilè':'when',
    'yap':'they are / they will', 'ranje':'repair', 'kouran':'electricity', 'gaz':'gas',
    'poko janm dekonble':'have not yet been rescued from the rubble', 'poko janm':'have not yet',
    'dekonble':'clear rubble / rescue from rubble', 'classe':'classes, not individual people',
    'anba':'under', 'souple':'please', 'sil vou ple':'please',
    'bonjou':'hello', 'bonswa':'good evening', 'eske':'whether / question marker',
    'yo prevwa':'they predict / forecast', 'volkan':'volcano', 'vre':'really / true',
    'kote pou mwen domi':'a place for me to sleep', 'kote pou mwen dòmi':'a place for me to sleep',
    'kominot':'community', 'cominot':'community', 'pak':'park',
    'ki pa tombe':'which did not collapse', 'expertise':'expert assessment',
    'fanm':'women', 'maison':'houses', 'pou tout':'for all', 'bezyen':'need',
    'syen ijyn':'hygienic care',
    'médicaments':'medicines', 'manque de':'lacks', 'couvertures':'blankets', 'eau potable':'drinking water', 'secours':'rescue',
    'est fermé depuis':'has been closed for (elapsed duration)', 'jours':'days',
    'chauffage':'heating', 'en panne':'broken / not working', 'conducteurs':'drivers',
    'crue':'flood', 'emporté':'swept away', 'itinéraire':'route',
    'calefactor':'heater', 'dejó de funcionar':'stopped working', 'mantas':'blankets',
    'ruta alternativa':'alternative route', 'inundación':'flood',
    'fue arrasado por':'was swept away by', 'arrasado':'swept away, not merely flooded',
    'ہمارے پاس':'we have', 'لوگوں کے لیے':'for people', 'کھانا':'food',
    'سیلاب':'flood', 'کی وجہ سے':'because of: the preceding phrase is the cause; the following phrase is the result', 'سڑکیں':'roads', 'بند ہیں':'are closed',
    'کیا آپ':'can you, not can you also', 'کمبل':'blankets', 'بھیج سکتے ہیں':'can send',
    'ہمیں':'we need', 'خیموں':'tents', 'کی ضرورت ہے':'are needed',
    'پھنسے ہوئے ہیں':'are trapped', 'عمارت':'building', 'لوگ':'people',
    'ghar':'home', 'sharan':'shelter', 'dera':'camp', 'rehne ke liye':'to live in',
    'logon':'people', 'avyashak he':'are needed', 'kinare par':'on the bank', 'kade hein':'are standing',
}


def repeated_location_terms(text):
    """Preserve unfamiliar repeated terms following the Creole locative nan."""
    import re
    result=[]
    common=set(TERMS) | {'ki','yo','nou','mwen','yon','tout','sa','la','li','se','pa'}
    for match in re.finditer(r'\bnan\s+([^\W\d_]+(?:\s+\d+)?)',text,re.I):
        term=match[1]
        if term.casefold().split()[0] in common:
            continue
        if len(re.findall(r'(?<!\w)'+re.escape(term)+r'(?!\w)',text,re.I))>1:
            result.append(term)
    return tuple(dict.fromkeys(result))


def guidance_for(text):
    import re
    candidates = [(match.start(),match.end(),term,meaning)
                  for term,meaning in TERMS.items()
                  for match in re.finditer(r'(?<!\w)'+re.escape(term)+r'(?!\w)',text,re.I)]
    chosen=[]
    for start,end,term,meaning in sorted(candidates,key=lambda item:-(item[1]-item[0])):
        if not any(start < b and end > a for a,b,_,_ in chosen):
            chosen.append((start,end,term,meaning))
    found=list(dict.fromkeys(f'{term} = {meaning}' for _,_,term,meaning in sorted(chosen)))
    names=repeated_location_terms(text)
    if names:
        found.append('Keep these repeated source location terms verbatim, without translating their spelling: '+', '.join(names))
    return ('Relevant vocabulary (preserve each meaning in context):\n'+'; '.join(found)
            +'\nPreserve negation, actors, amounts, places and questions. Do not infer extra facts.\n') if found else ''
