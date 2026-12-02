# Refaktor harnessu ISPC Builtins Lab

Cel to jedna wznawialna kampania, kt?ra korzysta z obecnego runnera, dobiera dowody dla agent?w i przechodzi do kolejnego zadania po zapisaniu werdyktu. Zaczynaj?c now? sesj?, przeczytaj ten plik i `git status` w worktree `ispc-lab-harness` na ga??zi `lab/harness-refactor`. Aktualizuj list? po ka?dym etapie. Zamykaj pozycj? po wykonaniu jej sprawdzenia i dopisz ?cie?k? do dowodu.

## Stan na 2026-11-30

- LangGraph odtwarza trzy archiwalne werdykty. SQLite zapisuje punkty wznowienia. Pydantic sprawdza dane na wej?ciu. [Kod odtwarzania](harness_replay.py) ? [Wyniki pr?b](/home/zwo7a/ispc-campaigns/popcnt-harness-replay-001/replay.json)
- Adapter zapisuje zlecenie przed uruchomieniem kolejki lub AGY. Po restarcie sprawdza istniej?cy proces albo potwierdzenie. Gdy potwierdzenia brakuje, zwraca `dispatch_unverified`. [Adapter](harness_dispatch.py) ? [Pr?ba wznowienia kolejki](/home/zwo7a/ispc-campaigns/popcnt-harness-dispatch-replay-001/reconciliation.json)
- P0 sprawdza awarie, r?wnoleg?y start, podmienione dowody i odrzucone raporty. Sprawdzenia u?ywaj? symulowanego agenta i wykonawcy kolejki. [Testy](harness_tests/)
- Operator nadal dostarcza plik zadania i wybiera nast?pny target. Brakuje indeksu FTS5, test?w jako?ci kontekstu i pe?nej kampanii na ?ywo. Przep?yw OpenBot *ISPC Builtins Lab ? kolejka POPCNT* nadal uruchamia `ispc-lab-popcnt-sequence`. Kod refaktoru jest lokalny w oddzielnym worktree.

## Kolejno?? zmian

Mo?na przygotowa? etapy 1 i 2 niezale?nie. Etap 3 ??czy ich wyniki. Etap 4 sprawdza ca?o?? na ?ywo, a etap 5 prze??cza OpenBot po sprawdzeniu zmiany przez operatora. Dla ka?dego etapu zachowaj dow?d z w?a?ciwej ?cie?ki wykonania.

### 0. Baza wiedzy o builtinach

- [x] [Campaign research](campaign_research.py) starts from LangGraph when configured. The planner gets the pinned source scope, cases and missing questions. It can reuse sourced findings and send a scoped brief through the existing [Antigravity adapter](dispatch_agy.py).
- [x] Shared scope locks and a persisted launch and dispatch receipt prevent duplicate submission. The first benchmark can run while research is pending. Later rounds receive up to five local reports. The cited Markdown report and dispatch evidence are retained with a validated JSON summary. The import CLI can retain an earlier original PDF with reviewed findings.
- [x] [Offline integration tests](harness_tests/test_campaign_research.py) cover nonblocking startup, delivery recovery across restart, partial coverage, uncertain submission and import.
- [x] [Family-scoped research](campaign_research.py) now defaults to `level="family"` across `targets` and `types` with optional `leaders` (current best implementations and patch excerpts). Different cells and baselines in the same family reuse one shared family report without re-launching research; verified in [test_campaign_research.py](harness_tests/test_campaign_research.py).
- [x] Native family research now exports a complete variant snapshot through `--research-brief`. The external provider requires the snapshot and waits for a report import. The shared scope includes the snapshot fingerprint, so an older report cannot satisfy a changed snapshot.
- [x] [POPCNT export verification](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/verification.json) matched all 252 cases from the 63-target x86 inventory against the actual Gemini brief, including historical caller data, an AVX2 x16 official mask regression and SSE4.2 alias mapping. All 16 harness tests passed. Non-x86 status comes from inventory notes. The native Gemini run and report import are pending.
- [x] [Live Antigravity verification](/home/zwo7a/ispc-campaigns/campaign-agy-research-oeyavsqq/verification.json): the configured Gemini returned a structured, five-question brief for the real AVX2 int64 reduce_equal packet. The 240-second research run timed out before it produced a report. A second controller recovered that outcome without launching another worker. No separate Gemini API credentials are used.
- [ ] Verify a complete sourced report through Antigravity. Locate and import the manually produced POPCNT PDF when available. OpenBot still uses the previous entry point.


- [ ] Przechowuj research w dokumentacji projektu, niezale?nie od wynik?w poszczeg?lnych kampanii. Raport ma okre?la? rodzin?, zakres, wersje ISPC i LLVM, por?wnane implementacje, ?r?d?a, wnioski oraz pytania otwarte. Zachowuj kr?tkie notatki w Markdown, dane dowodowe w report.json i odno?nik do oryginalnego PDF, je?li istnieje.
- [ ] Przy rozpocz?ciu pracy nad nowym builtinem lub przypadkiem sprawd?, co ju? mamy. Je?li istotnego kontekstu brakuje, zle? osobnemu agentowi jednorazowy research i zapisz wynik w bazie. Przy cz??ciowym pokryciu uzupe?nij braki. Importuj istniej?ce opracowania, w tym r?czny research Gemini dla POPCNT, bez ponawiania tej samej pracy.
- [ ] Daj agentom sta?y punkt wej?cia do bazy wiedzy oraz mo?liwo?? wyszukania konkretnych ustale? po rodzinie, typie, targecie lub technice. Agent mo?e si?gn?? po ?r?d?a na dowolnym etapie. Publikacja raportu nie blokuje pierwszej propozycji i ca?y raport nie trafia automatycznie do ka?dego promptu.
- [ ] Sprawd?, ?e dwie kampanie tej samej rodziny znajduj? ten sam istniej?cy raport, mog? otworzy? jego ?r?d?a, a brak raportu nie blokuje pracy. Przy r?wnoleg?ym starcie dla nowego zakresu sprawd?, ?e powstaje jedno zlecenie researchu.

### 1. Kontrakty agent?w i testy P1

- [ ] Zdefiniuj wersjonowane modele Pydantic dla propozycji, recenzji i odno?nika do dowod?w. Zacznij od `harness_dispatch.py`, istniej?cego dopuszczania propozycji w runnerze i `harness_tests/`.
- [ ] Pod??cz odpowiedzi do runnera. Odrzu? niepoprawny JSON, inny target, zmienione wej?cie i znany duplikat. Runner nadal odrzuca r??ne propozycje, kt?re emituj? ten sam kod.
- [ ] U?yj odpowiedzi z archiwum oraz poprawnej propozycji testowej. Sprawd? liczb? dopuszczonych, odrzuconych i powt?rzonych propozycji. Ka?de odrzucenie ma mie? konkretny pow?d. Przed testem z dostawc? zapisz bud?et wywo?a? i limit czasu.

### 2. Kontekst agenta i wyszukiwanie FTS5

- [ ] Zindeksuj raporty, werdykty i odno?niki do kodu w SQLite FTS5. Przypisz ka?demu wpisowi target, typ, mask?, wersj? LLVM i ?cie?k? dowodu, je?li te dane istniej?. Umie?? kod indeksowania i wyszukiwania obok modu??w harnessu, a przypadki w `harness_tests/`.
- [ ] Z??? wersjonowany prompt z bazowego kodu, w?a?ciwych wywo?a?, poprzednich pr?b i ostatniej przyczyny odrzucenia. Podaj agentowi ?r?d?a oraz limit kontekstu.
- [ ] Zapisz pytania z oczekiwanymi raportami przed testem. Uwzgl?dnij regresj? mieszanej maski SKX, nieudane A/A dla pojedynczego pasma i podobne wyniki dla innych target?w. Por?wnaj trafno?? pierwszych pi?ciu wynik?w, dob?r targetu i typu, liczb? token?w oraz powt?rzone propozycje z obecnym r?cznie sk?adanym kontekstem. Ustal pr?g przed odtworzeniem zestawu.
- [ ] Rozwa? samodzielne zapytania agenta do archiwum dopiero po wykazaniu, jakich dowod?w brakuje przy sta?ym wyszukiwaniu.

### 3. Sterowanie kampani?

- [x] [Shared LangGraph round routing](campaign_graph.py) now runs preparation, proposal, evaluation and decision. The standalone masked POPCNT screen and the prepared-variant queue call the same graph.
- [x] [Shared campaign entry point](harness_campaign.py) reads scope from the packet and rules from the policy. A regression triggers a new proposal with recent evidence. LangGraph resumes its pending stage from SQLite. A confirmed candidate goes to the operator for review.
- [x] [POPCNT and reduce_equal restart proof](/home/zwo7a/ispc-campaigns/shared-campaign-graph-l6hrl9py/verification.json): real fixture manifests with a simulated agent and evaluator. Both campaigns reached two evaluated rounds, and the first report survived restart without a second evaluation. Suites: 167 passed, 5 skipped.
- [x] Packet validation accepts compiler target identifiers and typed measurement labels without a family whitelist. Actual execution requires a reviewed fixture, a matching ISPC compiler and supported CPU.
- [ ] Connect next-task selection, automatic retries for deferred measurements and archive context. Verify a live campaign through the shared entry point before switching OpenBot.


- [ ] Z jednej konfiguracji uruchom wyb?r gotowego zadania, propozycj?, dopuszczenie, pomiar, przegl?d i nast?pne zadanie. Udost?pnij baz? wiedzy agentom podczas ca?ej kampanii. Pod??cz `harness_replay.py` i `harness_dispatch.py` do obecnych adapter?w kolejki i runnera. Zapisuj przyczyn? braku gotowego zadania lub zako?czenia kampanii.
- [ ] Zachowaj pojedyncz? blokad? hosta, zamro?one progi i bud?ety, kontrol? poprawno?ci i etapy pomiarowe runnera. Nieudane A/A odk?ada pomiar. Wyczerpany bud?et ko?czy kampani? z werdyktem.
- [ ] Odtw?rz sukces, regresj? i niestabiln? baz? od pocz?tku do przypisanego nast?pnego zadania. Przerwij kontroler przed i po wys?aniu oraz przy niepe?nym potwierdzeniu. Dwa kontrolery mog? doprowadzi? do co najwy?ej jednego wys?ania i jednego pomiaru dla tego samego zlecenia.

### 4. Kampania POPCNT na ?ywo

- [ ] Wybierz jedno gotowe zadanie, dostawc? i bud?et. Sprawd? wcze?niej dost?pno?? dostawcy. Gdy praca potrzebuje niezale?nego agenta, najpierw sprawd? dost?pnego darmowego dostawc?, zgodnie z instrukcj? labu.
- [ ] Przeprowad? kampani? przez prawdziwego agenta i runner. Sprawd? prawid?owy restart po zleceniu, zachowanie przy braku odpowiedzi i zapis ko?cowego werdyktu. Zachowaj raporty i potwierdzenia.
- [ ] Por?wnaj liczb? zlece?, token?w, czas narzutu kontrolera i powt?rzone prace z bazowym przebiegiem o tym samym zakresie. Powt?rzony pomiar po restarcie blokuje prze??czenie. Progi kosztu i czasu ustal przed kampani?.

### 5. Prze??czenie OpenBot i porz?dkowanie

- [ ] Zapisz zatwierdzony kod w ga??zi u?ywanej przez lab. Podczas przegl?du wska? wyniki etapu 4 oraz sprawdzony spos?b powrotu do poprzedniego wej?cia.
- [ ] Po przegl?dzie zmie? wej?cie przep?ywu OpenBot. Sprawd? start, ponowny odczyt dzia?aj?cego procesu i ko?cowy raport. Potwierd?, ?e przep?yw u?ywa w?a?ciwego worktree i konfiguracji.
- [ ] Po przej?ciu u?ywanych wywo?a? usu? zb?dn? ?cie?k? sterowania. Zachowaj dowody z poprzednich kampanii.

## Ustalenia po przeglądzie planu

- Harness sam uruchamia testy poprawności i pomiary propozycji dopuszczonych przez walidację. Operator decyduje o przyjęciu łatki po otrzymaniu wyników.
- Pierwsza wersja wyszukiwania podaje agentowi do pięciu pasujących raportów z lokalnego archiwum, w tym trafne nieudane próby. Każdy raport ma odnośnik do źródła.
- Jeśli porównanie kodu bazowego z nim samym nie przejdzie progu stabilności, harness odkłada pomiar i zapisuje przyczynę. W międzyczasie może analizować raporty, przygotować propozycje i sprawdzać poprawność. Przed automatycznym wznowieniem czeka na niższe obciążenie i ponownie sprawdza stabilność pomiaru. Limit to trzy dodatkowe sprawdzenia po pierwszym niepowodzeniu. Po wykorzystaniu limitu zapisuje wynik „pomiar odłożony” z przyczyną. Budżet kampanii nadal obowiązuje.
- Pierwsza kampania na żywo obejmie AVX2 x16 POPCNT dla liczb 32-bitowych po przygotowaniu testów i ustaleniu progów. Próba jest zaliczona, jeśli po restarcie harness dokończy pracę bez powtarzania zakończonych etapów i wyda wiarygodny werdykt. Prawidłowe odrzucenie wolniejszej poprawki jest wynikiem zaliczającym próbę.


## Obs?uga wielu rodzin builtin?w

- [x] Wydzielono opcjonalny benchmark po potwierdzeniu do rejestru adapter?w. Adapter POPCNT zachowuje zgodno?? z zapisanymi politykami `official_popcnt` i `combined_popcnt`. Kolejka odczytuje przypadki z pakietu i wybranego adaptera. Wsp?lny odczyt instrukcji dzia?a dla asemblera i skompilowanych benchmark?w.
- [x] Kolejka obs?uguje identyfikator `pakiet:target:typ`, dzi?ki czemu dwie rodziny mog? u?ywa? tego samego targetu i typu. Zachowano odczyt istniej?cych identyfikator?w `target:typ`. Test sprawdza wznowienie dw?ch zada? i odrzucenie dw?ch identyfikator?w wskazuj?cych ten sam pakiet.
- [x] Ponownie obliczono informacj? o regresji SKX na archiwalnym raporcie i skompilowanych binariach. Etap, przypadek, pomiar i liczba instrukcji s? identyczne z [zapisanym wynikiem](/home/zwo7a/ispc-campaigns/popcnt-skx-x16-feedback-002/results/01-fallback-2-feedback.json).
- [x] W [pr?bie dw?ch rodzin](/home/zwo7a/ispc-campaigns/builtin-family-harness-001/results/state.json) nowy harness wczyta? potwierdzony POPCNT SKX z archiwum i przeprowadzi? `reduce_equal` AVX2 x8 int64 przez kompilacj?, niezale?ny wzorzec, testy i pomiar wst?pny. Werdykt to regresja, wi?c nie uruchomiono pomiaru potwierdzaj?cego. Ponowne przekazanie zlecenia odczyta?o zako?czony stan bez uruchamiania drugiej pr?by. Kontroler po wznowieniu z raportem `reduce_equal` wybra? pro?b? o now? propozycj?. [Weryfikacja wznowienia](/home/zwo7a/ispc-campaigns/builtin-family-harness-001/verification.json)
- [x] Zaliczone testy obejmuj? 159 test?w runnera i 6 test?w harnessu. Pi?? test?w runnera pomini?to. [Log runnera](/home/zwo7a/ispc-campaigns/builtin-family-harness-001/tests.log)
- [ ] Przy w??czaniu kolejnych rodzin przekazywa? rodzin? i pakiet w kontraktach agent?w, filtrach archiwum oraz zadaniach kampanii. Nazwy funkcji i regu?y poprawno?ci nale?? do pakietu lub adaptera. Og?lny wariant p?tli propozycji zast?pi osobn? p?tl? POPCNT w etapie sterowania kampani?.

## POPCNT family overnight run, 2026-12-01

- Native Gemini Deep Research started on the full 63-target, 252-variant brief. The browser confirmed that Gemini read the full inventory. The full rendered report and 37 source links were retained and imported as five sourced findings. The next stock-baseline cell resolved the shared report in a dry run.
- The [frozen family plan](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/night-plan.json) runs up to three passes within eight hours. Each pass uses the existing per-packet LangGraph campaign and the common benchmark host lock. A failed cell records its verdict and the next cell proceeds. A confirmed proposal becomes a local baseline in the next pass.
- Twelve varying cases are queued. Four start from confirmed LLVM 23 patches. Eight additional cases passed a stock-compiler fixture preflight, including the independent correctness oracle and caller inventory. [Coverage](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/night-coverage.json) records the remaining cases. The new fixtures have T1 coverage. The frozen official benchmark gate remains on the eligible archived packets.
- A two-pass supervisor smoke test with real Git and simulated evaluations verified failure isolation, promotion into the next pass, and restarting without replaying completed work. [Live queue state](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/supervisor.json).
- Per user instruction, the OpenBot interval monitor was paused and its wait closed. The queue switches priority after the current attempt via a Linux process-exit event. The supervisor persists local per-attempt and terminal events. An OpenBot webhook signing key is not available in this environment.
- [Correctness preflight](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/correctness-v2-verification.json) verified the stricter fixture on all eight cases without a confirmed leader. Each lane is checked under its own compile-time one-lane mask across every possible bit-count result. The driver checks every short tail length including zero, shifted data and guard cells. An intentional +1 error isolated to the static one-lane caller was rejected. Pending cases use the new pinned packet. The fixtures still sample 32-/64-bit inputs and validate compiled caller outputs, not the internal inactive result for every possible lowering.


- The original supervisor finished the SKX x16 int32 trial with a locally
  confirmed candidate. Its process exit woke the handoff. The new supervisor
  started AVX2 x16 int32 under the same plan and budget. Its frozen policy uses
  the strict packet, and its proposal context contains the imported Gemini
  report. The live process matched the saved launch command.
  [Handoff](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/priority-handoff.json)
  [Queue](/home/zwo7a/ispc-campaigns/popcnt-family-research-001/supervisor.json)

## Poteto workflow in new campaigns

- [x] Pin the proposal contract in campaign and family state. The LangGraph proposal stage now records a semantic invariant, a concrete counterexample with an expected result, a frozen caller label, and a result that would falsify the performance hypothesis. The controller rejects missing fields and unknown labels before evaluation. The runner owns the independent oracle, functional tests, and measurement.
- [x] Verify rejection, acceptance, and resume through the campaign entry point. All 18 [harness tests](harness_tests/) passed. A dry run of the frozen overnight queue exercised both proposal protocols and checked the order and fixture digests of all eight priority cases. Existing family state uses its original contract on restart.
- [ ] Verify the new proposal contract with a live proposal agent after the overnight run. The controller records suggested counterexamples for fixture review. The frozen oracle determines which inputs are executed.

## Continuous POPCNT tuning

- The continuous plan uses the same prepared cases and benchmark policies. It
  has no family-wide pass or time limit. Every cell attempt retains its own
  frozen round limit and timeout. A STOP file ends the family at an attempt
  boundary.
- The continuation waits on the overnight supervisor's process-exit event
  before taking the host lock. It inherits finished attempts and local
  leaders from a normal terminal state. Each later attempt starts from that
  cell's local leader when available. Up to eight earlier evaluation reports
  provide context, and retained binaries from the same fixture participate
  in generated-code deduplication.
- The family test confirms two successive promotions after inheriting a
  leader, reuse of prior evidence, and no repeated evaluation on restart.
  All 19 harness tests passed.
  [Continuation plan](/home/zwo7a/ispc-campaigns/popcnt-family-continuous-001/plan.json)

## Admission from the Gemini POPCNT experiment list

- The prepared queue is reconciled against the report's exact variant IDs and
  the frozen family inventory. The report lists 56 prioritized variants, of
  which 40 are runnable on this host. Twelve were already in the queue.
- The [admission runner](popcnt_research_queue.py) stages the 28 missing native
  fixtures from the strict, type-matched POPCNT templates. It validates each
  with the independent oracle and checks the compiled benchmark inventory.
  A validated fixture becomes a job with its exact Gemini hypothesis.
  The 16 prioritized unsupported cases get a stock compilation and emitted
  IR/assembly check, with no runtime or performance evidence implied.
- The admission runner uses an owned stop marker to wait for the existing
  process to finish its current attempt. It takes the benchmark host lock
  after the exit event, carries forward completed attempts and leaders, and
  puts new cases ahead of repeated tuning in the same pass. Existing caps and
  thresholds remain pinned per job.
- The real report and frozen inventory matched the expected 40 runnable,
  16 unavailable and 12 already queued entries in an inspection run. The two
  admission tests passed. [Admission evidence](/home/zwo7a/ispc-campaigns/popcnt-family-expanded-001/research-coverage.json)

- The first live admission admitted nine new native cases and compiled all 16
  unsupported baselines. Nineteen native preflights exposed hardcoded x16
  buffers in the inherited test fixture. A width-aware fixture now sizes chain
  and one-lane tests for each target, exhausts masks through width 16, and
  checks sampled masks including every singleton and its complement at larger
  widths. The benchmark sparse mask also uses the target width. The retry
  retains the prior failures and waits on the active attempt's process exit.
  [Retry evidence](/home/zwo7a/ispc-campaigns/popcnt-family-expanded-002/research-coverage.json)

- The retry verified all 19 corrected native fixtures against the scalar
  oracle and compiled caller inventory. The successor contains exactly the
  40 native Gemini experiments, preserved all 23 completed attempts and
  eight inherited leaders, and started AVX-512 SKX x32 int32. The 16
  unsupported targets retain compilation evidence only.
  [Active queue](/home/zwo7a/ispc-campaigns/popcnt-family-expanded-002/supervisor.json)

## Upstream benchmark on the exact POPCNT PR

- Frozen comparison for PR #8 uses the exact fork main and proposed compiler
  revisions. Both compile the unmodified benchmark workload at upstream
  revision d80a8d6e. Its checked C++ driver and common header differ from the
  older fork copies, so the runner uses the upstream files for both sides.
  The Google Benchmark revision and config template match across the sources.
- [Comparison runner](compare_upstream_popcnt.py) builds both compilers, checks
  both against the pinned scalar oracles, and measures all eight official
  cases on each of the eight changed targets. The frozen protocol uses 80
  pairs, an A/A gate with one alternate CPU, a layout control and a separate
  confirmation. It takes the benchmark host lock after the current tuning
  attempt finishes and resumes tuning after the measurements.
- The plan passed preflight against the real PR commits and fixture hashes.
  The detached comparator is waiting for the tuning process exit event.
  [Frozen plan](/home/zwo7a/ispc-campaigns/popcnt-pr8-upstream-001/plan.json)

## Plan zmiany pętli optymalizacji po kampanii POPCNT

Cel to szybciej odrzucać słabe kandydatury i zachować niezależną walidację finalistów. Strojenie implementacji pozostaje w ISPC.

### 1. Przypnij kontrakt i zbierz punkt odniesienia

- [ ] Z archiwalnych rund wylicz czas od propozycji do decyzji i czas hosta osobno dla kompilacji, wzorca, testów kompilatora i pomiarów. Uwzględnij odrzucone próby AVX2 x8 i zwycięzców SKX x16. W jednej potwierdzonej rundzie SKX x16 pomiary zajęły około 24 z 30 minut.
- [ ] Na istniejącym replayu utrwal bramki, progi, blokadę hosta i wznowienie bez powtarzania zakończonych etapów.

### 2. Rozdziel szybką selekcję od pomiaru potwierdzającego

- [ ] Podziel istniejący etap w `evaluate.py` na kompilację i porównanie emisji, szybką poprawność, krótki pomiar i potwierdzenie. Zapisuj decyzje w istniejącym LangGraphie. Wykorzystaj pakiety, cache kompilacji, `screen.py` i `paired.py` w granicach ich właściwych zastosowań.
- [ ] Odrzucaj duplikaty kodu po kompilacji. Dla unikalnych kandydatów sprawdź każde aktywne pasmo niezależnym skalarnym wzorcem pojedynczej operacji. Uwzględnij wartości graniczne, maski i końcówki. Próbki z umyślną zamianą POPCNT na `x != 0`, zamianą pasm i nadpisaniem poza wynikiem muszą odpaść.
- [ ] W krótkim pomiarze uwzględnij zależny łańcuch, niezależne operacje i reprezentatywne maski. Odrzucaj jednoznaczne porażki, a wątpliwe przypadki kieruj do dokładniejszego pomiaru. Dobierz liczbę par i progi na archiwalnych przykładach i zamroź je przed pilotażem. Zachowuj wyniki według scenariusza, także użyteczne specjalizacje, których nie można promować jako ogólnego lidera.

### 3. Oddziel poszukiwanie od walidacji końcowej

- [ ] Przypnij osobno zestaw poszukiwań i zestaw końcowy. Przed finałem nie przekazuj agentowi końcowych przypadków ani wyników. Po wykorzystaniu wyniku do zmiany implementacji zalicz przypadek do poszukiwań i wybierz nową niezależną walidację.
- [ ] Zachowaj `03_popcnt` jako publiczny punkt odniesienia. Poszukaj istniejącego kernela, który obserwuje wynik pojedynczego zliczania. Jeśli go nie ma, przygotuj oddzielny scenariusz z niezależnym wynikiem, innymi danymi i niewykorzystywanymi w selekcji maskami.
- [ ] Pełne testy poprawności, aktualizację oczekiwań testów kodu maszynowego i pomiary upstream przenieś na finał. Porównaj dokładny commit finalisty z pierwotną bazą, zapisz regresje i zbadany sprzęt. Przygotuj PR po tej bramce. Istniejący PR #8 zostaje punktem odniesienia.

### 4. Pilotaż i przełączenie

- [ ] Odtwórz archiwalne błędy poprawności, duplikaty, regresje, niestabilną bazę i zwycięzców. Porównaj oba przebiegi na tych samych wejściach. Sprawdź wznowienie po każdym etapie i odrzucenie promocji po niestabilnym A/A.
- [ ] Uruchom pilotaż na jednej parze target i typ POPCNT z potwierdzonym liderem, później sprawdź drugi builtin na jego własnym wzorcu. Przełącz po zmierzeniu krótszego czasu odrzucania słabych kandydatów, zachowaniu znanych zwycięzców i poprawnym wznowieniu. Budżet i warunek zakończenia po braku postępu przypnij przed startem.

### Podział wdrożenia na cztery zadania równoległe

- [ ] **A. Punkt odniesienia i kalibracja.** Z archiwów odtworzyć znane zwycięstwa, regresje, duplikaty, awarie i czasy etapów. Dodać powtarzalny raport kosztu i kryteria krótkiego pomiaru. Odbiór wymaga zgodności z archiwalnymi werdyktami i wyraźnego rozróżnienia brakujących danych od zera.
- [ ] **B. Ewaluator i wczesne odrzucanie.** Rozdzielić skompilowanie, deduplikację, poprawność, szybki pomiar i potwierdzenie. Odbiór wymaga braku pomiarów po duplikacie lub błędzie wzorca, zachowania starego wejścia, odzyskania dowodów po przerwaniu i pełnych logów każdej decyzji.
- [ ] **C. Poprawność i niezależna walidacja finalistów.** Przygotować wzorzec pojedynczego wywołania, kontrolę masek i końcówek oraz niezależny zestaw, którego nie widzą etapy selekcji. Odbiór wymaga wykrycia skrótu `x != 0`, zamiany pasm i nadpisania poza wynikiem oraz sprawdzenia, że po użyciu w doborze kandydatów zestaw traci status niezależnego.
- [ ] **D. Integracja i wznowienie.** Dodać rozdzielone etapy do LangGraphu i utrzymać jeden zapis stanu oraz blokadę hosta. Odbiór wymaga testów przerwania na granicach efektów, zachowania poprzednich wyników i braku awansu po niestabilnym A/A.

Zadania mają oddzielne worktree i wspólny przypięty stan wejściowy. Integrator
łączy wyniki po testach jednostkowych. Dopiero wtedy wykonuje jeden
odizolowany pilotaż i porównuje koszt z archiwum. Działająca kampania i
istniejące pomiary pozostają poza zakresem delegowanych zmian.

## Replay commands

Use a dedicated Python environment and install `harness-requirements.txt`.
Use a new local SQLite file and a distinct run ID for each archived result.

```sh
python scripts/builtins_lab/harness_replay.py --database /tmp/ispc-replay.sqlite --run-id skx-regression --cell avx512skx-x16:int32 --pause /absolute/path/evaluation.json
python scripts/builtins_lab/harness_replay.py --database /tmp/ispc-replay.sqlite --run-id skx-regression --cell avx512skx-x16:int32 /absolute/path/evaluation.json
```

The replay stores proposed actions and performs no builds, measurements, provider calls or target changes.

Run the restart tests with `python -m unittest discover -s scripts/builtins_lab/harness_tests`.

## Dispatch adapter

`harness_dispatch.py` accepts one decision action and a JSON job supplied by the
operator. It records the dispatch claim before calling the existing adapter.
A repeated call reads the queue state or the agent's original receipt. A claim
without corroborating evidence returns `dispatch_unverified` and requires
reconciliation before another delivery.

- `select_next_cell` accepts `{"kind":"queue","queue":"/abs/queue.json","output":"/abs/results"}`.
  The caller supplies the next campaign here.
- `request_review` and `request_proposal` accept an agent job with
  `kind: "agent"`, `task`, `repo`, `output`, and optional `timeout`.
  The prompt should give the exact output path under the job's `agent`
  directory. The expected artifact is `review.md` or `proposals.json`.

This adapter establishes delivery or reports uncertainty. Proposal admission,
target selection and automatic dispatch from OpenBot remain separate integration
steps.


## Uruchomienie kolejki etapowej 2026-12-02

- [x] Pilotaż AVX2 x16 int32 przeszedł krótki pomiar, kontrolowane wznowienie, potwierdzenie, lit, testy funkcjonalne i niezależną walidację na identycznym binarium ISPC. Propozycję z archiwum dostarczono raz. [Wynik pilotażu](/home/zwo7a/ispc-campaigns/harness-v2-pilot-003/verification.json)
- [x] Wspólny runner pobiera test poprawności z pakietu, a profil migracji określa przypadki pomiarowe i opcjonalnego dostawcę walidacji końcowej. Sprawdzono migrację prawdziwego pakietu reduce_equal z pełnymi etykietami i jawnym przypadkiem kontrolnym. Adaptera walidacji końcowej dla reduce_equal jeszcze nie ma. POPCNT ma osobny profil i adapter. [Konfiguracja POPCNT](/home/zwo7a/projects/ispc-harness-parallel-001/integration-final/scripts/builtins_lab/profiles/popcnt-staged.json)
- [x] W konfiguracji POPCNT zweryfikowano 40 pakietów, 40 niezależnych zestawów walidacji z zaliczonym natywnym testem i zachowanie 10 liderów oraz 38 zakończonych prób w historii nowej kolejki. Pełny stan źródłowy został w zatrzymanej starej kolejce. Próba 07 dla AVX-512 SKX x16 int64 przerwała się na generowaniu propozycji, przed oceną. [Dowód migracji](/home/zwo7a/ispc-campaigns/popcnt-family-staged-001/restage.json)
- [x] Lokalny commit e0c01e94. Przeszło 50 testów modułów i 58 testów harnessu. Dwa testy harnessu pominięto. Nowy kontroler wystartował z zadaniem AVX-512 SKX x32 int32. Sprawdzono zgodność uruchomionego procesu z zapisanym poleceniem i zajętą blokadę hosta. [Stan kolejki POPCNT](/home/zwo7a/ispc-campaigns/popcnt-family-staged-001/supervisor.json)

## Grupowa selekcja kandydatów

`evaluate_batch.py` uruchamia w LangGraph krótki pomiar wszystkich propozycji
przed wyborem prób do potwierdzenia. Jeden plik polityki przypina bazę, pakiet
i scenariusze dla całej grupy. Kompilację, deduplikację, wzorzec poprawności,
pomiary i blokadę hosta obsługują dotychczasowe etapy ewaluatora.

Pierwszy przebieg może zatrzymać się po zapisaniu `screens.json`.

```sh
python scripts/builtins_lab/evaluate_batch.py request-1.json request-2.json request-3.json \
  --policy policy.json --output /abs/batch --worker batch-1 \
  --limit 2 --audit-slots 1 --screen-only
```

Powtórz to samo polecenie bez `--screen-only`, aby uruchomić potwierdzenie.
Opcjonalny `--review review.json` przyjmuje listę identyfikatorów w polu
`priority` oraz SHA-256 pliku `screens.json` w polu `screens_sha256`.
Raporty wskazane przez manifest zawierają wyniki scenariuszy i pliki
zachowane przez ewaluator. Recenzja może zmienić kolejność tylko kandydatów
dopuszczonych przez krótki pomiar.

Bez recenzji warianty z `screen_pass` poprzedzają `screen_uncertain`.
`--limit` obejmuje też próby audytowe. Przy nadmiarze kandydatów audyt
wybiera powtarzalną próbkę spoza głównej selekcji. Próby zakwalifikowane,
lecz pominięte przez limit, trafiają do `deferred` w `selection.json`.
Pomiar wariantów odrzuconych statystycznie wymaga osobnego trybu kontrolnego.

Wznowienie wykorzystuje ukończone raporty i zapisaną selekcję. Niekompletny
raport wymaga sprawdzenia przed ponownym pomiarem. Narzędzie zapisuje wynik
potwierdzenia do przeglądu. Podłączenie tej komendy do kolejki i walidacja
finalistów w trybie grupowym wymagają kolejnego etapu.
Pilotaż grupowy powinien porównać obecną kolejkę z grupą bez recenzji oraz
z grupą z recenzją przy tym samym budżecie hosta.

Przeszło pięć testów grupy, 15 testów etapowego ewaluatora
i 58 testów harnessu. Dwa testy harnessu pominięto. Sprawdzono
kolejność etapów, wznowienie bez powtórki ukończonego pomiaru, limit wraz
z audytem oraz odrzucenie zmienionej łatki, niekompletnego raportu i recenzji
z obcym hashem. CLI odczytał rzeczywisty raport krótkiego pomiaru AVX2 x16
z `harness-v2-pilot-003` bez ponownego pomiaru.

### Analiza po krótkich pomiarach

Dodaj `--auto-review` do komendy grupowej, aby po zapisaniu `screens.json`
uruchomić recenzję przez istniejący adapter agy. Połączenie
`--auto-review --screen-only` zatrzymuje przebieg po analizie. Wznowienie
bez `--screen-only` wykorzystuje zapisane priorytety, nawet bez ponownego
podawania `--auto-review`. Nadal dostępna jest jawna recenzja `--review`.

Recenzent dostaje wyniki według scenariusza, przedziały ufności, stan
kontroli stabilności, fragment łatki i różnicę w asemblerze. Plik
`analysis.json` zapisuje wnioski, kolejność spośród zakwalifikowanych
wariantów oraz eksperymenty na następną rundę. Każdy eksperyment wskazuje
kandydata, zmierzony scenariusz, scenariusz z pakietu do sprawdzenia,
proponowaną zmianę, spodziewany efekt i warunek obalenia hipotezy. Pomysły
są propozycjami do sprawdzenia. Wybór do potwierdzenia nadal używa
zamrożonych reguł i limitu. Brak lub błąd recenzji zostaje zapisany, a
selekcja korzysta z domyślnej kolejności. Ukończona recenzja odtwarza
się bez ponownego wywołania dostawcy.

Recenzja agy przeszła na zachowanym krótkim pomiarze AVX2 x16 int32.
Wznowienie zachowało wynik i potwierdzenie dostarczenia bez nowego pomiaru
ani ponownej recenzji. Recenzent zgłosił brak pomiaru rzadkiej maski i
niepewność przypadku z maską stałą. Archiwalny pełny test pozwolił
niezależnie sprawdzić te uwagi. Czas rzadkiej maski spadł o 57,6% względem
bazy. W przypadku maski stałej górna granica przedziału 95% wyniosła
+0,94%, poniżej progu regresji 3%. Wciąż potrzeba pilotażu kilku
kandydatów w jednym przebiegu, by sprawdzić ranking i koszt recenzji.
[Recenzja](/home/zwo7a/ispc-campaigns/batch-review-final-kdxuqzww/analysis.json) · [Potwierdzenie](/home/zwo7a/ispc-campaigns/harness-v2-pilot-003/campaign/round-01/confirmation/confirmation/report.json)

### Pilotaż grupowy AVX-512 SKX x64 int32

Odtworzono dwa różne warianty POPCNT na tej samej bazie i pakiecie.
Recenzent otrzymał krótkie pomiary i przy limicie jednego potwierdzenia
wybrał tego samego kandydata co domyślna kolejność. Analiza zajęła
99 sekund i wskazała dodatkowe przypadki do pomiaru, między innymi
`reduce_all` i `chain_even`. Wznowienie wykorzystało zapisane raporty i
recenzję. Skrypt nie mógł wykonać nowych pomiarów.

Z archiwalnych czasów wychodzi 28 min 25 s pomiarów przy jednym
potwierdzeniu oraz 52 min 38 s przy dwóch, bez czasu budowania i
walidacji. Oszczędność około 46% pochodzi z limitu. Recenzja nie
zmieniła wyboru ani budżetu pomiarowego. Oba warianty odrzuciła
późniejsza walidacja na teście `3615.ispc`, sprawdzającym postać
generowanego LLVM IR. Pilotaż nie rozstrzyga, czy recenzent odzyskuje
więcej poprawnych zwycięzców od samego runnera.
[Wynik](/home/zwo7a/ispc-campaigns/batch-review-pilot-skx-x64-int32-001/result.json) · [Recenzja](/home/zwo7a/ispc-campaigns/batch-review-pilot-skx-x64-int32-001/reviewer/analysis.json)

### Pilotaż grupowy AVX-512 SKX x64 int64

Para z tą samą bazą i pakietem zawierała wariant odrzucony przez
krótki pomiar oraz finalistę z zaliczonym niezależnym zestawem testów.
Runner sam wybrał finalistę. Wymuszony priorytet dla odrzuconego
wariantu został zablokowany przed potwierdzeniem.

Pierwsza recenzja zwróciła opis zamiast identyfikatora zmierzonego
scenariusza. Po ograniczeniu pól do nazw z raportów i pakietu druga
recenzja została przyjęta po 103 s. Wybór nadal był taki sam.
Wznowienie wykorzystało zapisane raporty i recenzję. Nie powtarzano
benchmarków. Odtworzony koszt pomiarów to 28 min 2 s w obu trybach.

Recenzent wskazał między innymi stream_even i chain_even. W pełnych
pomiarach czas spadł odpowiednio o 34,0% i 30,3% względem bazy. Dla
losowej maski pełny pomiar zawęził górną granicę przedziału 95% do
+2,89% przy progu regresji 3%. Wyniki nie uzasadniły warunkowej
zmiany implementacji sugerowanej na wypadek regresji w chain_even.
Tylko jeden wariant kwalifikował się do potwierdzenia, więc ten pilotaż
nie mierzył jakości rankingu między zakwalifikowanymi.
[Wynik](/home/zwo7a/ispc-campaigns/batch-review-pilot-skx-x64-int64-003/result.json) · [Recenzja](/home/zwo7a/ispc-campaigns/batch-review-pilot-skx-x64-int64-003/reviewer/analysis.json) · [Pierwsza odpowiedź](/home/zwo7a/ispc-campaigns/batch-review-pilot-skx-x64-int64-002/reviewer/analysis.json)
