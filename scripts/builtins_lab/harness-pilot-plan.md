# Plan krytycznych pilotaży harnessu ISPC

Zakres obejmuje zmiany etapowego harnessu oraz grupowego odsiewu do lokalnego commita 9fd37af2. Plan jest propozycją protokołu. Progi i budżety niżej należy zamrozić przed uruchomieniem odpowiedniej sesji. Zapisanie planu nie uruchamia pomiarów ani nie zmienia czynnej kolejki.

## Co już wiemy

- Pilotaż AVX2 x16 int32 przeszedł wznowienie, pełne potwierdzenie, testy kompilatora, testy funkcjonalne i niezależną walidację na tym samym binarium. To pojedynczy kandydat.
- W parze SKX x64 int32 recenzent wskazał ten sam wariant co runner. Oba warianty odpadły później na sprawdzeniu kodu LLVM w 3615.ispc. Odtworzone 46% oszczędności dał limit jednego potwierdzenia. Porównanie pomijało budowę, walidację i czas recenzenta.
- W parze SKX x64 int64 runner zachował prawidłowego zwycięzcę. Tylko jeden wariant był uprawniony do potwierdzenia. Pierwszą recenzję odrzucono za format nazw scenariuszy, po poprawce druga przeszła w 103 s. Te próby nie rozstrzygają jakości rankingu recenzenta ani tego, czy jego hipotezy prowadzą do nowych ulepszeń.
- Grupowa komenda zapisuje potwierdzenia. Walidator finalistów jest osobnym krokiem. Automatyczne wywołanie go z grupy, integracja z aktywną kolejką, kontrola odrzuconych statystycznie i wspólna faza kompilacji przed pomiarami całej grupy to elementy do osobnego sprawdzenia lub wdrożenia. Dziś ewaluator kompiluje, sprawdza poprawność i mierzy kolejnych kandydatów wewnątrz fazy odsiewu.

## Decyzje poddane próbie

| Pytanie krytyczne | Co byłoby dowodem przeciw |
|---|---|
| Czy grupowanie oszczędza czas przy zachowaniu dobrych wariantów? | Ubytek zwalidowanego zwycięzcy spoza limitu, złe odrzucenie statystyczne albo zerowy zysk po doliczeniu budowy i walidacji. |
| Czy recenzent wnosi coś ponad sam odsiew? | Ten sam wybór w grupach z realną konkurencją, mniej zwalidowanych wyników, niewykonalne hipotezy albo opóźnienie większe od zysku. |
| Czy szybkie testy sprawdzają to, co trzeba? | Odrzucenie poprawnej zmiany za samą postać IR, przepuszczenie błędu semantycznego albo odrzucenie przez szum i zbyt wąski zestaw scenariuszy. |
| Czy wznowienie jest bezpieczne? | Powtórzenie zakończonego pomiaru lub zlecenia, pominięcie niedokończonej pracy, użycie starego raportu do innej łatki albo zmiana wyniku po restarcie. |
| Czy mechanizm jest wspólny dla rodzin? | Wspólny runner wymaga wiedzy o POPCNT, nazwy jego przypadków albo przyjmuje wynik bez niezależnej walidacji jako ukończony. |

## Protokół wspólny

- Osobny worktree i osobny katalog dowodów dla sesji. Zapisz SHA harnessu, bazy, łatek, pakietu i narzędzi, identyfikator CPU, przypięty rdzeń, stan hosta, konfigurację testu, scenariusze i progi. Zapisz z góry kolejność zgłoszeń, ziarna losowania, budżety, przyczyny przerwania i sposób zliczania wyniku.
- Kandydaci w grupie mają ten sam builtin, target, typ, baseline, pakiet, zasady poprawności i scenariusze. Kandydatów generuje się lub wybiera przed odczytem zamkniętych wyników. Zamieniony porządek zgłoszeń powstaje w osobnym odtworzeniu i służy wyłącznie do wykrycia wrażliwości na kolejność.
- Użyj blokady hosta i tego samego przypięcia CPU dla porównań. Przy każdej sesji pomiarowej zapisz wyniki A/A, czyli porównania bazy z tą samą bazą, i wyniki pomiarów kandydata z bazą. Organizuj próby w mieszanej kolejności w ramach tej samej sesji hosta. Awaria A/A oznacza odroczenie całej decyzji dla dotkniętych przypadków. Dopuszczalna jest jedna z góry określona powtórka. Po drugiej awarii punkt pozostaje nierozstrzygnięty. Progu nie rozszerza się po zobaczeniu wyniku.
- Oddziel zablokowaną przyczynę techniczną, niepoprawność, odrzucenie statystyczne, niepewność, odroczenie przez limit i końcową walidację. W szczególności pominięty przez limit pozostaje dostępny do późniejszych prób. Przypadek bez końcowej etykiety liczy się jako niezweryfikowany w mianowniku pokrycia.
- Recenzent dostaje wyłącznie krótkie raporty, dozwolone fragmenty kodu i asemblera, aktualny pakiet bez niezależnych przypadków oraz dozwolone identyfikatory prób. Zapisz identyfikator modelu, schemat i treść zlecenia. Pełne wyniki i niezależny zestaw końcowy są odcięte również na poziomie udostępnianych ścieżek. W badaniu rankingowym porównania zaczynają się po zamrożeniu decyzji wszystkich trybów.
- Osobno licz czas zajętości hosta przez budowę, szybkie i pełne pomiary oraz walidację. Mierz czas oczekiwania na recenzję i rzeczywisty czas całej ścieżki. Czas CPU mierzony przez benchmark jest metryką wydajności kandydata. Nie podstawiaj go za czas zajętości hosta.
- Zachowaj stan przed przerwaniem i po wznowieniu, surowe wyniki, statusy, błędy i identyfikatory raportów. W czasie pracy monitoruj zakończenie przez zdarzenia runnera. Każde odstępstwo od zamrożonego protokołu opisuje się oddzielnie i nie włącza do głównego porównania.

## Sesja 0. Kontrakty, bezpieczeństwo stanów i wznowienie

**Budżet** do 45 min pracy poza hostem pomiarowym. **Wejście** dotychczasowe raporty, małe fixture testowe i kopie stanów runnera.

1. Przeprowadź przerywanie po odebraniu propozycji, po pierwszym krótkim raporcie, po ostatnim krótkim raporcie, podczas wysyłania recenzji, po zapisaniu selekcji i po pierwszym pełnym potwierdzeniu. Dodaj próbę po pełnej walidacji. Policz rozpoczęte i zakończone wywołania. Niedokończony etap musi mieć ślad i jawną ścieżkę odzyskania. Niepewnego zlecenia do dostawcy nie wysyłaj automatycznie drugi raz.
2. Przetestuj złą i zmienioną łatkę, zmienioną bazę, pakiet, raport lub artefakt, stare potwierdzenie, obcy hash, podstawioną ścieżkę, dwa procesy na tym samym katalogu i próbę równoległego pomiaru na tym samym hoście. Potwierdź zgodność binarium użytego w końcowej walidacji.
3. Dla recenzji wymuś timeout, limit dostawcy, brak odpowiedzi, powtórzony identyfikator, nieznany przypadek oraz priorytet kandydata odrzuconego. Sprawdź, czy kolejka propozycji pauzuje na limicie dostawcy, a opcjonalna recenzja wraca do domyślnej kolejności. Sprawdź także ten sam wynik w dwóch odtworzeniach reguły audytu i to, że audit-slot zabiera miejsce z limitu.
4. Sprawdź przekładanie pakietu, profilu i historii migracji. Użyj udokumentowanego przypadku 40 pakietów POPCNT, 10 zachowanych liderów i 38 zapisanych zakończonych prób jako odtworzenia historycznego. Sprawdź dodatkowo wejście reduce_equal bez kopiowania reguł POPCNT.

**Zaliczenie** zero podwójnych zakończonych pomiarów lub dostaw, zero obejść poprawności, wycieków lub podmian tożsamości, zero automatycznych awansów po stanie niepewnym. Rozbieżność zatrzymuje dalsze kosztowne sesje do naprawy. Wynik nieznanego holdoutu musi zachować status holdout_pending.

## Sesja 1. Odtworzenie ślepe i sprawdzenie szybkich testów

**Budżet** do 60 min poza hostem pomiarowym. **Wejście** trzy dotychczasowe próby plus kontrolowana grupa z dwiema kwalifikującymi się łatkami.

1. Na zapisanych raportach odtwórz trzy przypadki kontrolne. Archiwalny AVX2 ma zachować pełny pozytywny wynik, SKX int32 ma pozostawić dwa odrzucenia w walidacji, SKX int64 ma zachować dokładnie jednego zwycięzcę i zablokować próbę awansu wolniejszego wariantu. Odtworzenia sprawdzają kontrakt i nie wchodzą do oceny skuteczności recenzenta.
2. Na zachowanych binariach sprawdź wyłącznie 3615.ispc dla bazy i obu SKX int32. Zapisz, jakiej właściwości pilnuje test. Rozdziel wymagany kontrakt generowanego kodu od oczekiwania pojedynczego wzorca LLVM IR. W drugim przypadku zleć przegląd oczekiwania testowego razem z niezależnym testem semantycznym. Próba nie zmienia oczekiwań testu.
3. Przygotuj przypadki kontrolne poprawności. Użyj równoważnej emisji, celowej zamiany pasm, błędu na ogonie lub rzadkiej masce i rozmyślnego pominięcia ważnego scenariusza. Zmierz koszt szybkiego testu kodu kompilatora oddzielnie. Wczesny test ma być konfigurowalny przez rodzinę. Jeśli tej opcji brak, potraktuj próbę jako kwalifikację koncepcji i oznacz integrację jako zależność przed wdrożeniem.

**Zaliczenie** błędne i zduplikowane warianty nie wchodzą do pomiaru; kontrola kodu ma uzasadniony kontrakt, łapie znany błąd i przepuszcza wariant zgodny ze sprawdzaną właściwością. Wstępny cel kosztu dla dodatkowego testu to maksymalnie 15 s na gotowym binarium, liczony poza czasem budowania. Brak uzasadnionego, szybkiego testu oznacza pozostawienie tego sprawdzenia w pełnej walidacji.

## Sesja 2. Kalibracja i przypadki graniczne

**Budżet** do 90 min hosta. **Próba** po dwa niezależne bloki dla jednej grupy AVX2 i jednej AVX-512, wraz z okresami, w których host pokazuje typowy szum.

- Zamroź obecny krótki profil, np. 20 par tam, gdzie tak działa obecna polityka. W krótkiej próbie uwzględnij maskę pełną, częściową i zmienną, zależny łańcuch lub redukcję, scenariusz pamięciowy i przypadek kontrolny. Każda rodzina wybiera analogiczne, rzeczywiste scenariusze. Pokaż też przypadek, w którym szybki profil celowo pomija scenariusz mogący dać zysk.
- Uruchom A/A krótkiego profilu i tanią kontrolę listy przypadków pełnego potwierdzenia, aby zbadać, czy da się wcześniej wykryć problem, który powstrzymał wcześniejszą próbę SKX x32. Dopiero po tych próbach wybierz profil do sesji 3, bez wglądu w jej wyniki. Zapisz, ile fałszywych alarmów daje dodatkowa kontrola.
- Włącz wariant o efekcie bliskim progowi i wariant ze znaną regresją. Przypadek niejednoznaczny ma pozostać dostępny, a niestabilna baza ma skończyć się odroczeniem. Raportuj rozkład czasu i odstających wyników. Kontrolowane obciążenie do próby odporności zapisuj oddzielnie od pomiarów skuteczności.

**Zaliczenie** wykryta niestabilność nie prowadzi do odrzucenia kandydata, a kontrola blisko progu nie zmienia zamrożonych reguł. Wyniki obu hostowych bloków ze stabilną bazą pozwalają odtworzyć znane kierunki zmian. Brak odtworzenia ogranicza wnioski do testów przepływu.

## Sesja 3. Porównanie trzech trybów przy tym samym budżecie

**Pierwszy etap** trzy grupy po 4 kandydatów, przynajmniej dwie grupy z minimum dwoma różnymi kwalifikującymi się wariantami i co najmniej jednym zwalidowanym zwycięzcą w danych referencyjnych każdej z tych dwóch grup. Dobór daje celowo trudne przypadki. Dopisz oddzielną grupę bez dobrego kandydata do oceny fałszywych awansów, gdy budżet na to pozwoli. Pierwsza próba ma wykryć wyraźne problemy; sens statystyczny oceni druga, niezależna seria.

**Zamrożone tryby**

1. Obecna kolejka. Odsiew i ewentualne potwierdzenie kolejnego kandydata w zaplanowanym porządku.
2. Grupowy odsiew. Najpierw wszystkie krótkie próby, następnie selekcja runnera i limit dwóch pełnych potwierdzeń.
3. Ten sam grupowy odsiew oraz recenzent. Te same raporty, kolejność zgłoszeń, progi i limit dwóch. Zaplanowany timeout recenzji 120 s z domyślną kolejnością po niepowodzeniu.

Ustaw wspólną kopertę **100 min hosta na grupę** dla procesu decyzyjnego i dodatkowo raportuj wyniki przy jednym i przy dwóch pełnych potwierdzeniach. Każde ustawienie limitu ma osobny katalog decyzji i wskazuje te same zamrożone raporty. 100 min i limit liczby to osobne ograniczenia. Zmierz koszt sekwencji „odsiej wszystko” w tej kopercie i moment pierwszego poprawnego zwycięzcy. W pomiarze każdego trybu raportuj tylko działania, które zdążyłby zakończyć. W głównym porównaniu każdy tryb startuje w takim samym stanie cache. Dla jakości decyzji użyj identycznych zapisanych pomiarów jako porównania sparowanego. Kolejność po przetasowaniu służy do pomiaru wrażliwości. Nie przedstawiaj odtworzonego czasu jako rzeczywistego czasu pełnej kolejki.

**Niezależna etykieta** Maksymalnie 8 h rzeczywistego hosta łącznie na sesję 3, w tym brakujące pomiary do etykiet i co najmniej jedna grupa z zapisanym rzeczywistym czasem całej ścieżki. Limit 100 min definiuje odrębne porównanie trybów na grupę. Ponowne odtwarzanie decyzji ma koszt poza hostem pomiarowym. Odczytaj sprawdzone archiwa albo daj pełny pomiar i walidację wszystkim kwalifikującym się, niezależnie od wyboru trybu. Wylosuj co najmniej po jednym statystycznie odrzuconym na grupę z takimi odrzuceniami. Jego niezależny pomiar wymaga oddzielnej ścieżki badawczej, bo produkcyjna funkcja potwierdzenia zgodnie z kontraktem go odmówi. Ścieżka badawcza musi ponownie mieć poprawność i identyczny pakiet, nie zmienia produkcyjnej decyzji ani lidera. Zmierz też losową próbkę kandydatów pominiętych przez limit jako osobną kategorię. Brak pełnego wyniku oznacza niezweryfikowany przypadek; nie wyliczaj z niego skuteczności odrzucenia.

**Pomiar i decyzja**

- Za poprawnego zwycięzcę licz unikatowy wariant po pełnym potwierdzeniu, testach kompilatora, testach funkcjonalnych i niezależnym zestawie. Główna miara to liczba takich wariantów na godzinę hosta oraz udział grup, w których tryb znalazł co najmniej jednego. Raportuj też pominiętych zwycięzców, koszt przegranych i czas do pierwszego zwycięzcy. Wyniki przypadków zachowuj oddzielnie. Nie uśredniaj regresji kontrolnej z dobrym wynikiem z innego przypadku.
- Wstępne zaliczenie grupy bez recenzji wymaga zachowania co najmniej jednego zwycięzcy w każdej grupie z takim wynikiem referencyjnym i co najmniej 20% mniej czasu hosta na pełnych śladach wobec kolejki przy porównywalnym wyniku. Alternatywny sukces przy tej samej kopercie to więcej zwalidowanych ulepszeń. Jeden zaobserwowany fałszywy odrzut statystyczny wymaga diagnozy i ponownej, nowej próby przed rozszerzeniem.
- Recenzent zyskuje podstawę do włączenia dopiero wtedy, gdy odzyska zwycięzcę pominiętego przez sam runner albo doprowadzi do nowego zwycięzcy w sesji 4, bez utraty zwalidowanego wyniku dostępnego bez recenzji w porównywanej komórce. Taki sygnał musi powtórzyć się w drugiej, niezależnej grupie. Zapisz zmianę rankingu i zgodność odpowiedzi z regułami, także gdy model odmówi lub zwróci zły format. Samo nazwanie interesującego scenariusza świadczy o użyteczności analizy, nie o lepszej selekcji.
- Zgłoś liczebności i niepewność per grupa. Przy zerze błędów w 12 niezależnych kontrolach jednostronna granica 95% dla ryzyka to około 22%. Przy 29 takich próbach to około 10%. Wspólna baza i podobne warianty zwiększają zależność. Do rozszerzenia zbieraj kontrole w kolejnych grupach i rodzinach, zamiast traktować warianty tej samej łatki jako nowe obserwacje.

## Sesja 4. Czy hipotezy poprawiają implementacje

**Budżet** do 3 h hosta, po jednym zestawie na dwóch różnych komórkach. Na komórkę przygotuj najwyżej dwie nowe, sprawdzalne łatki. Zapisz jedną hipotezę z recenzji i jedną hipotezę przygotowaną bez recenzji przez ten sam proces propozycji. Wyrównaj budżet propozycji, wyboru i pomiarów. Z góry ustal scenariusz, kierunek efektu, falsyfikator i chronione przypadki. Przy dzieleniu jednego limitu między ramiona wylosuj pierwszeństwo i pokaż, które próby budżet uciął.

Sprawdź nowe warianty w tej samej drabince. Wynik mierz najpierw względem rodzica pomysłu i tej samej zamrożonej bazy. Potwierdź na pełnym pakiecie oraz niezależnej walidacji. Pomysły oparte na błędnej interpretacji A/A, niezgodne z danymi lub tylko proponujące powtórkę oznacz jako takie. Jeśli dowody uzasadniają wyłącznie doprecyzowanie pomiaru, zapisz to bez generowania łatki na siłę.

**Zaliczenie** nowy kandydat potwierdza kierunek przewidzianego efektu, przechodzi pełną walidację i zachowuje wymagane przypadki kontrolne. Do wniosku, że recenzja pomaga, potrzebna jest niezależna powtórka przewagi. Brak nowej poprawki jest pełnoprawnym wynikiem.

## Sesja 5. Druga rodzina i próbna integracja z kolejką

**Budżet** do 3 h hosta po poprzednich bramkach. Użyj już sprawdzonego pakietu reduce_equal jako drugiej rodziny. Jeżeli nie ma działającego niezależnego zestawu końcowego, najpierw sprawdź działanie do holdout_pending. Pozytywne zaliczenie od wejścia do ostatecznej walidacji wymaga niezależnie przejrzanego zestawu przypadków dla tej rodziny. Tego wymogu nie zastępuje walidacja POPCNT.

- W tymczasowej kolejce przeprowadź ścieżkę grupową z zapisaną recenzją oraz bez niej. Włącz osobne wywołanie walidatora finalistów z przeglądniętym adapterem i sprawdź zachowanie po przerwaniu między potwierdzeniem a walidacją. Tożsamość zwycięzcy i historii pozostaje przypięta do właściwej rodziny i komórki.
- Przed użyciem na aktywnej kolejce wykonaj przebieg równoległy w trybie doradczym. Decyzje nowego trybu zapisują się oddzielnie od produkcyjnego stanu i nie powodują podwójnych pomiarów. Rzeczywiste przełączenie może nastąpić na granicy komórki po zamknięciu wyników. Sprawdź powrót do poprzedniego kontrolera na tym samym zestawie raportów bez utraty historii i bez ponownego pomiaru.
- Przypadek nieobsługiwanej ISA, brak adaptera albo brak danych końcowych odracza wynik z zapisaną przyczyną. Poza miernikiem wydajności sprawdź, że nazwy przypadków, ścieżki źródłowe, test poprawności i scenariusze walidacji pochodzą z pakietu.

**Zaliczenie** obie rodziny przechodzą tę samą ścieżkę z własnym pakietem, błędna konfiguracja zatrzymuje próbę, a opcja grupowa nie traci historii. Uruchomienie produkcyjne i domyślna recenzja to dwie niezależne decyzje.

## Budżet i werdykt

Łączny pierwszy budżet wynosi **do 15 h 30 min hosta** dla sesji 2–5 oraz **do 1 h 45 min** dla sesji 0–1 poza pomiarami. Nie obejmuje drugiej niezależnej serii potrzebnej do wniosków o skuteczności ani czasu oczekiwania na host. Budżet to górne ograniczenie, a nie powód do powtarzania dobrych archiwalnych pomiarów. Ustal oddzielny koszt prac implementacyjnych nad brakującą integracją albo adapterem przed uruchomieniem zależnej sesji.

Werdykt dla każdej zmiany ma jeden z trzech wyników: **zaliczona w sprawdzonym zakresie**, **niezaliczona** albo **nierozstrzygnięta**. Obok zapisz zakres, zmianę względem obecnej kolejki, naruszoną regułę, fałszywe odrzucenia, koszt hosta i wynik audytu. Awaria infrastruktury, brak etykiet lub zbyt mało grup pozostawiają pytanie otwarte. Brak dowodu przewagi recenzji pozostawia ją opcjonalną.

## Pokrycie zmian

| Zmiana | Sesja i warunek zaliczenia |
|---|---|
| Pakiety, wzorzec poprawności, wykrywanie zamiany pasm, deduplikacja kodu | 0–1. Błędne lub duplikujące kandydatury nie powodują uruchomienia benchmarku. |
| A/A, krótki pomiar, niejednoznaczność i progi | 2–3. Zaszumiony wynik odroczony; jakość odsiewu sprawdzona z niezależną etykietą. |
| Wspólna faza odsiewu, budżet, audyt, zachowanie odroczonych | 0, 3. Pomiary całej grupy poprzedzają pełne potwierdzenie. Audyt mieści się w limicie, a odroczenie zachowuje możliwość dalszej próby. |
| Graf stanów, zapis raportów, wznowienie, blokada hosta, limit dostawcy | 0, 5. Bez podwójnego pomiaru, dostawy, awansu ani utraty historii. |
| Automatyczna recenzja, identyfikatory scenariuszy, reguły awansu | 0, 3. Niepoprawny priorytet nie obchodzi bramek. Porównanie ocenia realną różnicę w wyborze. |
| Wnioski i hipotezy do poprawy kodu | 4. Nowa, zwalidowana poprawka oceniana względem procesu bez recenzji. |
| Pełne potwierdzenie, lit, testy funkcjonalne i niezależny zestaw | 0–1, 3, 5. Zgodna tożsamość binarium i osobny status przy braku danych końcowych. |
| Migracja i niezależność od rodziny, próbna integracja kolejki | 0, 5. Zachowanie stanu i ścieżka drugiej rodziny z własnymi przypadkami. |

## Dowody wejściowe

- [Pilotaż etapowy AVX2](/path/to/local-lab/ispc-campaigns/harness-v2-pilot-003/verification.json)
- [Grupa SKX int32](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int32-001/result.json)
- [Grupa SKX int64](/path/to/local-lab/ispc-campaigns/batch-review-pilot-skx-x64-int64-003/result.json)
- [Plan i stan harnessu](/path/to/local-lab/projects/ispc-lab-harness/scripts/builtins_lab/harness-plan.md)
