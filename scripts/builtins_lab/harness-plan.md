# Refaktor harnessu ISPC Builtins Lab

Ścieżki pod `/path/to/local-lab/` wskazują lokalne archiwa kampanii. Punktem odniesienia do przepływu sterowania jest kod harnessu w tym repozytorium.

Cel to jedna wznawialna kampania, kt?ra korzysta z obecnego runnera, dobiera dowody dla agent?w i przechodzi do kolejnego zadania po zapisaniu werdyktu. Zaczynaj?c now? sesj?, przeczytaj ten plik i `git status` w worktree `ispc-lab-harness` na ga??zi `lab/harness-refactor`. Aktualizuj list? po ka?dym etapie. Zamykaj pozycj? po wykonaniu jej sprawdzenia i dopisz ?cie?k? do dowodu.

## Stan na 2026-11-30

- LangGraph odtwarza trzy archiwalne werdykty. SQLite zapisuje punkty wznowienia. Pydantic sprawdza dane na wej?ciu. [Kod odtwarzania](harness_replay.py) ? [Wyniki pr?b](/path/to/local-lab/ispc-campaigns/popcnt-harness-replay-001/replay.json)
- Adapter zapisuje zlecenie przed uruchomieniem kolejki lub AGY. Po restarcie sprawdza istniej?cy proces albo potwierdzenie. Gdy potwierdzenia brakuje, zwraca `dispatch_unverified`. [Adapter](harness_dispatch.py) ? [Pr?ba wznowienia kolejki](/path/to/local-lab/ispc-campaigns/popcnt-harness-dispatch-replay-001/reconciliation.json)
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
- [x] [POPCNT export verification](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/verification.json) matched all 252 cases from the 63-target x86 inventory against the actual Gemini brief, including historical caller data, an AVX2 x16 official mask regression and SSE4.2 alias mapping. All 16 harness tests passed. Non-x86 status comes from inventory notes. The native Gemini run and report import are pending.
- [x] [Live Antigravity verification](/path/to/local-lab/ispc-campaigns/campaign-agy-research-oeyavsqq/verification.json): the configured Gemini returned a structured, five-question brief for the real AVX2 int64 reduce_equal packet. The 240-second research run timed out before it produced a report. A second controller recovered that outcome without launching another worker. No separate Gemini API credentials are used.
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
- [x] [POPCNT and reduce_equal restart proof](/path/to/local-lab/ispc-campaigns/shared-campaign-graph-l6hrl9py/verification.json): real fixture manifests with a simulated agent and evaluator. Both campaigns reached two evaluated rounds, and the first report survived restart without a second evaluation. Suites: 167 passed, 5 skipped.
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
- [x] Ponownie obliczono informacj? o regresji SKX na archiwalnym raporcie i skompilowanych binariach. Etap, przypadek, pomiar i liczba instrukcji s? identyczne z [zapisanym wynikiem](/path/to/local-lab/ispc-campaigns/popcnt-skx-x16-feedback-002/results/01-fallback-2-feedback.json).
- [x] W [pr?bie dw?ch rodzin](/path/to/local-lab/ispc-campaigns/builtin-family-harness-001/results/state.json) nowy harness wczyta? potwierdzony POPCNT SKX z archiwum i przeprowadzi? `reduce_equal` AVX2 x8 int64 przez kompilacj?, niezale?ny wzorzec, testy i pomiar wst?pny. Werdykt to regresja, wi?c nie uruchomiono pomiaru potwierdzaj?cego. Ponowne przekazanie zlecenia odczyta?o zako?czony stan bez uruchamiania drugiej pr?by. Kontroler po wznowieniu z raportem `reduce_equal` wybra? pro?b? o now? propozycj?. [Weryfikacja wznowienia](/path/to/local-lab/ispc-campaigns/builtin-family-harness-001/verification.json)
- [x] Zaliczone testy obejmuj? 159 test?w runnera i 6 test?w harnessu. Pi?? test?w runnera pomini?to. [Log runnera](/path/to/local-lab/ispc-campaigns/builtin-family-harness-001/tests.log)
- [ ] Przy w??czaniu kolejnych rodzin przekazywa? rodzin? i pakiet w kontraktach agent?w, filtrach archiwum oraz zadaniach kampanii. Nazwy funkcji i regu?y poprawno?ci nale?? do pakietu lub adaptera. Og?lny wariant p?tli propozycji zast?pi osobn? p?tl? POPCNT w etapie sterowania kampani?.

## POPCNT family overnight run, 2026-12-01

- Native Gemini Deep Research started on the full 63-target, 252-variant brief. The browser confirmed that Gemini read the full inventory. The full rendered report and 37 source links were retained and imported as five sourced findings. The next stock-baseline cell resolved the shared report in a dry run.
- The [frozen family plan](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/night-plan.json) runs up to three passes within eight hours. Each pass uses the existing per-packet LangGraph campaign and the common benchmark host lock. A failed cell records its verdict and the next cell proceeds. A confirmed proposal becomes a local baseline in the next pass.
- Twelve varying cases are queued. Four start from confirmed LLVM 23 patches. Eight additional cases passed a stock-compiler fixture preflight, including the independent correctness oracle and caller inventory. [Coverage](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/night-coverage.json) records the remaining cases. The new fixtures have T1 coverage. The frozen official benchmark gate remains on the eligible archived packets.
- A two-pass supervisor smoke test with real Git and simulated evaluations verified failure isolation, promotion into the next pass, and restarting without replaying completed work. [Live queue state](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/supervisor.json).
- Per user instruction, the OpenBot interval monitor was paused and its wait closed. The queue switches priority after the current attempt via a Linux process-exit event. The supervisor persists local per-attempt and terminal events. An OpenBot webhook signing key is not available in this environment.
- [Correctness preflight](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/correctness-v2-verification.json) verified the stricter fixture on all eight cases without a confirmed leader. Each lane is checked under its own compile-time one-lane mask across every possible bit-count result. The driver checks every short tail length including zero, shifted data and guard cells. An intentional +1 error isolated to the static one-lane caller was rejected. Pending cases use the new pinned packet. The fixtures still sample 32-/64-bit inputs and validate compiled caller outputs, not the internal inactive result for every possible lowering.


- The original supervisor finished the SKX x16 int32 trial with a locally
  confirmed candidate. Its process exit woke the handoff. The new supervisor
  started AVX2 x16 int32 under the same plan and budget. Its frozen policy uses
  the strict packet, and its proposal context contains the imported Gemini
  report. The live process matched the saved launch command.
  [Handoff](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/priority-handoff.json)
  [Queue](/path/to/local-lab/ispc-campaigns/popcnt-family-research-001/supervisor.json)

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
  [Continuation plan](/path/to/local-lab/ispc-campaigns/popcnt-family-continuous-001/plan.json)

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
  admission tests passed. [Admission evidence](/path/to/local-lab/ispc-campaigns/popcnt-family-expanded-001/research-coverage.json)

- The first live admission admitted nine new native cases and compiled all 16
  unsupported baselines. Nineteen native preflights exposed hardcoded x16
  buffers in the inherited test fixture. A width-aware fixture now sizes chain
  and one-lane tests for each target, exhausts masks through width 16, and
  checks sampled masks including every singleton and its complement at larger
  widths. The benchmark sparse mask also uses the target width. The retry
  retains the prior failures and waits on the active attempt's process exit.
  [Retry evidence](/path/to/local-lab/ispc-campaigns/popcnt-family-expanded-002/research-coverage.json)

- The retry verified all 19 corrected native fixtures against the scalar
  oracle and compiled caller inventory. The successor contains exactly the
  40 native Gemini experiments, preserved all 23 completed attempts and
  eight inherited leaders, and started AVX-512 SKX x32 int32. The 16
  unsupported targets retain compilation evidence only.
  [Active queue](/path/to/local-lab/ispc-campaigns/popcnt-family-expanded-002/supervisor.json)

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
  [Frozen plan](/path/to/local-lab/ispc-campaigns/popcnt-pr8-upstream-001/plan.json)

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

### Wynik integracji i status pilotażu

- Cztery prace połączono lokalnie w `lab/harness-v2-integration`, w osobnym worktree. Integracja wymaga dokładnego powiązania raportu potwierdzenia z hashem i ścieżką raportu krótkiego pomiaru. Sprawdzono odrzucanie brakującego, zmienionego i obcego dowodu.
- Na zintegrowanym kodzie przeszło 71 testów, dwa natywne testy opcjonalne pominięto. Nie ustawiono jeszcze krótkiego profilu jako domyślnego na podstawie archiwalnej kalibracji.
- Dotychczasowa kampania została zatrzymana. Oddzielny pilotaż używa sprawdzonej archiwalnej łatki AVX2 x16 int32, nowego pakietu poprawności oraz rzeczywistej kompilacji i pomiarów. Symulowane jest jedynie dostarczenie propozycji i przerwanie kontrolera po zapisaniu dowodu krótkiego pomiaru. Potwierdzenie i brak powtórzenia tej próby wymagają odczytu wyniku pilotażu.
  [Log pilotażu](/path/to/local-lab/ispc-campaigns/harness-v2-pilot-001/pilot.log)
- Wynik pilotażu: kontroler przerwany po zapisaniu dowodu krótkiego pomiaru wznowił pracę bez ponownego pomiaru i bez drugiego zapytania o propozycję (jeden przebieg `screen`, `proposal_deliveries: 1`). Werdykt to `deferred_noisy_baseline`: bramka A/A uznała bazę za zbyt zaszumioną, więc etap potwierdzenia nie został osiągnięty. [Weryfikacja pilotażu](/path/to/local-lab/ispc-campaigns/harness-v2-pilot-001/verification.json)
- Walidacja finalisty (lit, testy funkcjonalne, zapieczętowany holdout) i trasa replay dla statusów krótkiego pomiaru są połączone w `lab/harness-v2-final` (worktree `ispc-harness-parallel-001/integration-final`, commit `a201b30a`). Walidacja wymaga identycznego skompilowanego kompilatora, zgodnego typu elementu i niezmienionego holdoutu. Na tym commicie przeszło 51 testów harnessu (2 pominięte) oraz 10 zestawów testów modułów. Holdout i lit są w testach symulowane. Walidacja finalisty nie jest jeszcze wpięta w `harness_campaign`.
- Do aktywacji brakuje: wpięcia walidacji finalisty jako osobnego claimu, pilotażu, który dojdzie do potwierdzenia (stabilna baza A/A), regeneracji pakietów strict z nową tabelą lane'ów oraz decyzji o wznowieniu kampanii `popcnt-family-expanded-002` (zatrzymanej plikiem `STOP` w trakcie próby `07/avx512skx-x16-int64`).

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

- [x] Pilotaż AVX2 x16 int32 przeszedł krótki pomiar, kontrolowane wznowienie, potwierdzenie, lit, testy funkcjonalne i niezależną walidację na identycznym binarium ISPC. Propozycję z archiwum dostarczono raz. [Wynik pilotażu](/path/to/local-lab/ispc-campaigns/harness-v2-pilot-003/verification.json)
- [x] Wspólny runner pobiera test poprawności z pakietu, a profil migracji określa przypadki pomiarowe i opcjonalnego dostawcę walidacji końcowej. Sprawdzono migrację prawdziwego pakietu reduce_equal z pełnymi etykietami i jawnym przypadkiem kontrolnym. Adaptera walidacji końcowej dla reduce_equal jeszcze nie ma. POPCNT ma osobny profil i adapter. [Konfiguracja POPCNT](/path/to/local-lab/projects/ispc-harness-parallel-001/integration-final/scripts/builtins_lab/profiles/popcnt-staged.json)
- [x] W konfiguracji POPCNT zweryfikowano 40 pakietów, 40 niezależnych zestawów walidacji z zaliczonym natywnym testem i zachowanie 10 liderów oraz 38 zakończonych prób w historii nowej kolejki. Pełny stan źródłowy został w zatrzymanej starej kolejce. Próba 07 dla AVX-512 SKX x16 int64 przerwała się na generowaniu propozycji, przed oceną. [Dowód migracji](/path/to/local-lab/ispc-campaigns/popcnt-family-staged-001/restage.json)
- [x] Lokalny commit e0c01e94. Przeszło 50 testów modułów i 58 testów harnessu. Dwa testy harnessu pominięto. Nowy kontroler wystartował z zadaniem AVX-512 SKX x32 int32. Sprawdzono zgodność uruchomionego procesu z zapisanym poleceniem i zajętą blokadę hosta. [Stan kolejki POPCNT](/path/to/local-lab/ispc-campaigns/popcnt-family-staged-001/supervisor.json)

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
[Recenzja](/path/to/local-lab/ispc-campaigns/batch-review-final-kdxuqzww/analysis.json) · [Potwierdzenie](/path/to/local-lab/ispc-campaigns/harness-v2-pilot-003/campaign/round-01/confirmation/confirmation/report.json)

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
[Wynik](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int32-001/result.json) · [Recenzja](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int32-001/reviewer/analysis.json)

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
[Wynik](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int64-003/result.json) · [Recenzja](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int64-003/reviewer/analysis.json) · [Pierwsza odpowiedź](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int64-002/reviewer/analysis.json)

## Szczegółowy protokół pilotażu

[Plan krytycznych pilotaży](harness-pilot-plan.md)

### Krytyczny pilotaż. Sesje 0–2

Sprawdzono cztery zestawy testów harnessu z izolowaną blokadą. Przeszło
117 testów. Dwie pominięte w zwykłym przebiegu próby wykonano osobno na
zachowanym kompilatorze i obie zaliczono. Odtworzono werdykty pięciu
archiwalnych kandydatów oraz sprawdzono 40 komórek i 38 wpisów historii
migracji.

W 3615.ispc baza generuje llvm.ctpop.v64i32. Obie odrzucone łatki
generują zamiast tego sekwencje intrinsics AVX-512. FileCheck powtórzył
różnicę poniżej sekundy na binarium. Badanie potwierdza tanią kontrolę
kontraktu IR. Nie rozstrzyga, czy oczekiwany wzorzec powinien się zmienić.
Pełna walidacja nadal rozstrzyga poprawność oraz możliwość awansu.

Zamrożono dwa bloki kalibracji dla AVX2 i AVX-512, wraz z archiwalnym
zwycięzcą i znaną regresją. Kolejka POPCNT oddała host po bezpiecznej
granicy. Kontroler kalibracji automatycznie oddaje host kolejce po
zapisaniu wyniku.
[Weryfikacja](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/result.json) · [Próby natywne](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/native-tests.log) · [Wejścia kalibracji](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/calibration-frozen.json) · [Stan](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/handoff-state.json)

#### Wynik kalibracji i otwarte zależności

Dwa bloki zajęły 737,66 s hosta. Cztery krótkie próby zakończyły
się odroczeniem po A/A. Pozostałe dwie dopuściły znanego kandydata
SKX jako niejednoznacznego. Żadna próba nie odtworzyła jednoznacznego
werdyktu z archiwum. Tania próba A/A pełnego zestawu nie zakwalifikowała
żadnego z czterech przebiegów. Nie zmieniano progów ani nie
uruchamiano porównania grup na podstawie tych wyników.

W 3 120 obserwacjach surowych prób A/A tylko jedna miała czas
ścienny ponad 5% wyższy od CPU. Test ten nie potwierdza preempcji
jako źródła szumu i nie identyfikuje mechanizmu zmian szybkości.
W obu próbach SKX ze stabilnym A/A rozkład czasu official_even
przecinał próg. Pełny stary pomiar pokazał większe efekty w
stream_even i chain_even, których obecny krótki profil nie obejmuje.
Do oddzielnej próby kontrolnej zamrożono dwa bloki A/A na CPU 2 i 4
z tymi samymi binariami i progami. Brak stabilnego CPU kończy
kwalifikację bez automatycznego przejścia do nowych pomiarów.
[Werdykt](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/calibration-verdict.json) · [Diagnoza danych](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/aa-diagnostics.json) · [Próba CPU](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-cpu-control/protocol.json)

Pakiet reduce_equal AVX2 x8 int64 przeszedł na obu zachowanych
kompilatorach kompilację, test poprawności i sprawdzenie listy 22
przypadków w bieżącym runnerze. Brak niezależnego adaptera dla tej
rodziny nadal blokuje zaliczenie pełnego przepływu. Przygotowano też
konkurencyjną łatkę AVX2 dla sesji 3, złożoną ze zgodnych wersji
archiwalnych na wspólną bazę. Zachowany kompilator tej implementacji
zaliczył aktualny pakiet ścisły. Nie pobrano nowych czasów.
[Druga rodzina](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/second-family-qualification/verification.json) · [Konkurent AVX2](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/session-03-candidate-preparation/candidate.json)

Historia testu 3615.ispc potwierdza, że sprawdzenie ctpop dla SKX x64
dodano razem z wyborem tej postaci IR (bdf8e1a2). Oba inne warianty
zaliczyły szybki wzorzec poprawności, ale odpadły na oczekiwanym IR.
W pilotażu dodatkowy test IR ma status informacyjny. Pełne obowiązujące
lit nadal blokuje awans. [Rozstrzygnięcie](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/codegen-disposition.json)

#### Diagnoza szumu A/A i kwalifikacja próbkowania (2026-12-02)

Próba na CPU 2 i 4 zakończyła się wynikiem `no_stable_cpu`: CPU 2 zaliczył
2 z 4 kontroli, CPU 4 1 z 4. Szum miał wspólną składową na poziomie procesu.
W jednej parze wszystkie scenariusze przesuwały się razem (średnia korelacja
log-ilorazów do 0,67), a rozrzut zależał od chwili, nie od CPU. W WSL
`taskset` przypina tylko wirtualny procesor, a Hyper-V nie wiąże go z fizycznym
rdzeniem, więc wybór „stabilnego CPU” nie ma podstaw. Korekta przez scenariusz
kontrolny pogarsza przedziały: w ±6% mieści się 11/32 przypadków wobec 18/32 bez
korekty. Normalizacja przez pozostałe scenariusze jest niedopuszczalna w A/B.

Zamrożone A/A bez zmiany progów [0,94; 1,06], z 20 parami:
- r1 (obecnie: 1 przebieg na proces) w tej samej sesji: 0/4 kontroli, 9/20 przedziałów poza progiem, ok. 37 s na kontrolę.
- r3 (mediana z 3 przeplatanych powtórzeń w procesie): 3/4, potem 3/4; reguła obalona.
- r5 (mediana z 5): 4/4, wszystkie przedziały w ±2%, ok. 150 s na kontrolę (4x r1).

Werdykt: r5 kwalifikuje się jako próbkowanie krótkiego pomiaru. Runner obsługuje je
od `40169fda` (opcjonalne `process_repetitions` w profilu `screen`, 220 testów OK).
Aktywna kolejka POPCNT nadal używa r1. Następny krok: parametr
`repetitions`/agregat mediany w `paired.run_arm` dla każdej rodziny, potem
powtórzenie sesji 2 (odtworzenie archiwalnych werdyktów) na r5. Kolejka POPCNT
w trakcie prób stała na limicie dostawcy propozycji (Antigravity), a blokadę hosta
trzymała także podczas uśpienia. To luka: host stoi wtedy bezczynnie.
[CPU A/A](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-cpu-control/calibration-state.json) · [r1 vs r3](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-repeat-control/calibration-state.json) · [r3 vs r5](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-repeat5-control/calibration-state.json)

#### Ponowna kwalifikacja kr?tkiego pomiaru na medianie pi?ciu przebieg?w

Zlecono odtworzenie dw?ch blok?w sesji 2 na zachowanych i zweryfikowanych
binariach AVX2 oraz AVX-512. Zachowano przypadki, kolejno??, liczb? par,
progi i wymagane werdykty. Jedyna zmiana ustawie? pomiaru to
`process_repetitions=5` w kr?tkich pr?bach i kontrolach A/A. Limit
powt?rzenia to 4662 s, czyli pozosta?y czas pierwotnego limitu 90 min
po odj?ciu 737,66 s obu wcze?niejszych blok?w. Kontroler czeka na
granic? kom?rki POPCNT, a po pr?bie oddaje kolejce host. Osobny proces
czeka na jego zako?czenie i zapisuje zwi?z?y werdykt. Sesje 3?5
pozostaj? zale?ne od wyniku kwalifikacji.
[Protok??](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/calibration-frozen.json) ? [Przekazanie hosta](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/handoff-state.json) ? [Werdykt po zako?czeniu](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/calibration-verdict.json)

Powiadomienie OpenBot o zako?czeniu pod??czono przez odczyt klucza z sejfu OpenBot. Nadawca czeka na zako?czenie procesu zapisuj?cego werdykt i wysy?a jedno podpisane zdarzenie z ponowieniami tego samego identyfikatora. Odbi?r zdarzenia jest do sprawdzenia po zako?czeniu kalibracji.

#### Przegl?d archiwum przed por?wnaniem tryb?w

Sprawdzono 288 katalog?w rund. W 75 s? raporty z potwierdzonym
skr?tem ?atki, pogrupowane w 47 zbior?w wed?ug targetu, typu, rewizji
bazy i skr?tu pakietu. Archiwa zawieraj? po jednym zwalidowanym
zwyci?zcy dla AVX2 x16 int32, SKX x64 int64 i SSE4.1 x8 int64.
?aden zestaw nie ma archiwalnych dowod?w na pe?n? grup? czterech
propozycji z dwiema kwalifikuj?cymi si? emisjami. Skan liczy zg?oszone
progi z wcze?niejszych pomiar?w, a nie kwalifikacj? w aktualnym
profilu. Do sesji 3 trzeba uzupe?ni? grupy i sprawdzi? emisj?,
poprawno?? oraz pomiary na wsp?lnych pakietach. Etykiety pozostaj?
w zbiorze operatora, poza wej?ciem recenzenta.
[Inwentarz archiwum](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/session-03-archive-audit.json)

Sprawdzenie nak?adania na t? sam? rewizj? bazy da?o 2 ?atki AVX2,
4 SKX i 3 SSE4.1. Do wymaganych liczebno?ci brakuje co najmniej
dw?ch AVX2 i jednej SSE4.1. Liczby obejmuj? kandydat?w ze starszych
pakiet?w i mog? spa?? po deduplikacji kodu maszynowego. ?aden nowy
kandydat nie zosta? zakwalifikowany bez pomiaru.
[?atki na wsp?ln? baz?](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-isolated/session-03-source-pool.json)


#### Zweryfikowany wynik kalibracji r5 (2026-12-02)

Oba bloki odtworzyły komplet zamrożonych werdyktów. Sprawdzono zadania
zapisane w sześciu raportach i ponownie wyznaczono werdykty z tych
raportów. Każde porównanie krótkiego profilu miało 20 par, medianę
pięciu przebiegów, CPU 4 i zaliczone porównanie bazy z samą sobą.

| Blok | AVX2 x16 int32 | SKX x64 int64, oczekiwany zysk | SKX x64 int64, oczekiwana regresja | Dodatkowa kontrola A/A pełnego zestawu |
|---|---|---|---|---|
| 1 | screen_pass | screen_pass | screen_regression | AVX2 i SKX zaliczone |
| 2 | screen_pass | screen_pass | screen_regression | SKX zaliczony, 6 przypadków AVX2 poza granicami |

Powtórka zajęła 4 153,68 s hosta, przy limicie 4 662 s. Progi i
przypadki krótkiego profilu pozostały zamrożone. Ten wynik kwalifikuje
krótki profil, a przy pełnych pomiarach nadal obowiązuje osobna
kontrola A/A. OpenBot odebrał zdarzenie. Sprawdzono także argumenty
wznowionego procesu kolejki POPCNT i stan `running` w jej nadzorcy
dla komórki `01/sse2-i32x4-int32`.
[Werdykt](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/calibration-verdict.json) · [Protokół](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/calibration-frozen.json) · [Przekazanie hosta](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-r5-calibration/handoff-state.json) · [Nadzorca kolejki](/path/to/local-lab/ispc-campaigns/popcnt-family-staged-001/supervisor.json)


#### Sesja 3. Przygotowanie grup po kalibracji r5

Przygotowano po cztery różne emisje dla AVX2 x16 int32, SKX x64 int64
i SSE4.1 x8 int64. Dobór uzupełniły dwie redukcje bajtów dla AVX2 i
wariant z tablicami przesuniętymi dla SSE4.1. Dwie archiwalne łatki SKX
dały ten sam kod maszynowy. Jedną zastąpił wariant z przesuniętymi
tablicami na ścieżce stałej maski parzystych pasm. Każda z 12 końcowych
łatek oraz każda z trzech baz przeszła kompilację wywołań ISPC, niezależny
wzorzec poprawności z pakietu i kontrolę listy scenariuszy. Weryfikacja
używała izolowanego ISPC slim z podmienionym bitcode targetu. Akceptacja
właściwego pomiaru wymaga tej samej kontroli na binariach pełnego runnera.

Zapisano wejścia trzech trybów, wspólną bazę, skróty łatek i pakietów,
dwie kolejności, 20 par z medianą pięciu przebiegów, opublikowany limit
100 min hosta na grupę, 8 h dla sesji, limity 1 i 2 pełnych potwierdzeń
oraz 120 s dla recenzji. Zapisano tę samą blokadę hosta, której używa
kolejka POPCNT. Raporty recenzenta mogą korzystać wyłącznie z krótkich
wyników i dopuszczonych źródeł. Przed odcięciem dostępu reviewerowi
nie udostępniono żadnych etykiet referencyjnych.

Porównanie pozostaje nieuruchomione. Istniejący grupowy runner wywołuje
budowę i krótki pomiar kolejno dla każdej łatki. Brakuje jednej
wznawialnej ścieżki, która wykorzysta przygotowane binaria całej
grupy, policzy wspólną kopertę hosta, zachowa potwierdzenia po
przerwaniu oraz przeprowadzi niezależny audyt statystycznie
odrzuconych i walidację finalistów. Odsiewy z archiwum mają inne
próbkowanie, więc stanowią odniesienie, a dwie uprawnione emisje
w co najmniej dwóch grupach trzeba potwierdzić pomiarem r5. Sesja 4
czeka na porównanie i hipotezę. Dla sesji 5 sprawdzono istniejące
dowody `reduce_equal` (22 przypadki, zgodne skróty dwóch
kompilatorów, zaliczony wzorzec). Zarejestrowano adapter POPCNT,
a `reduce_equal` nadal czeka na własny niezależny zestaw i próbę
zachowania `holdout_pending`. Kontroler aktywnej kolejki nie
został przełączony.

Zaliczone testy istniejących ścieżek to 9 dla grupowego runnera i
11 dla walidatora finalistów. Nie uruchomiono nowych benchmarków.
[Grupy](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03/source-groups-v2.json) · [Weryfikacja wywołań](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03/caller-preflight-v2.json) · [Wejścia porównania](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03/protocol-inputs-v2.json)

#### Sesja 3. Uruchomienie grupy POPCNT SKX x64 int64

Runner z commita 5ecc93ef najpierw przygotowuje i sprawdza poprawność
całej grupy, potem wykonuje krótki pomiar wszystkich kwalifikujących się
wariantów. Wyniki służą jednej fizycznej próbie i odtworzeniu trzech
reguł selekcji z identycznego zestawu danych. Ustalenie kolejności
poprzedza niezależne pełne etykiety, w tym losową próbkę odrzuconych.
Audyt nie zmienia statusu produkcyjnego. Czas na odtworzoną ścieżkę to
100 min. Margines na pomiary referencyjne i audyt tej grupy wynosi do
160 min jako jedna trzecia 8 h sesji. Zachowano pierwotne progi i jedną
powtórkę po niestabilnym A/A. 82 testy przeszły. Wejścia SKX sprawdzono
w rzeczywistym pakiecie bez dodatkowego pomiaru.

Uruchomiono kontroler przekazania hosta po granicy aktywnej komórki
POPCNT i nadawcę zdarzenia końcowego. Kontroler wznawia kolejkę
po zakończeniu pilotażu.
[Stan przekazania](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03-skx/handoff-state.json) · [Parametry startu](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03-skx/launch-inputs.json) · [Porównanie po zakończeniu](/path/to/local-lab/ispc-campaigns/harness-critical-pilot-001-session-03-skx/comparison.json)
