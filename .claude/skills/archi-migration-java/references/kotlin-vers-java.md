# Kotlin → Java : correspondances, pièges et outillage

À lire en phase 1 (inventaire des techniques) et chaque fois qu'une solution contient du code Java.
Les versions de JDK citées sont des repères : vérifie toujours ce que la version cible retenue
permet réellement avant de recommander une construction.

## Sommaire
1. Correspondances par idiome
2. Pièges de sémantique (ce qui compile mais change le comportement)
3. Compatibilité de l'API publique (Java et Kotlin)
4. Configuration Spring Boot
5. Concurrence
6. Tests pendant la migration
7. Outillage de build
8. Ce que Java 21 / 25 apporte si la cible est relevée

## 1. Correspondances par idiome

| Kotlin | Java 17 | Remarques |
|---|---|---|
| `data class` immuable (`val`) | `record` | Final, sans héritage. `copy()` → méthodes `withX(...)` ; `componentN` disparaît (déstructuration Kotlin perdue pour les utilisateurs). |
| `data class` à `var` | classe avec getters/setters, ou record + binding constructeur | Cas typique : `OutboxProperties` (voir §4). |
| `sealed class/interface` | `sealed interface … permits …` (+ `record`/`final class`) | Exhaustivité du `switch` vérifiée seulement à partir de Java 21. |
| `object` | `final class` + constructeur privé + membres `static`, ou `enum` singleton | `PartitionHasher`, `DistributionCalculator`, fabriques. |
| `companion object` / `@JvmStatic` / `@JvmField` | membres `static` ; constantes d'interface | `OutboxInstrumentation.NOOP` → `OutboxInstrumentation NOOP = new OutboxInstrumentation() {};` |
| arguments par défaut, `@JvmOverloads` | surcharges, *builder* ou objet de paramètres | Au-delà de 3 paramètres optionnels, préférer un builder. |
| arguments nommés | builder, objet de paramètres | Les exemples d'API Kotlin s'appuient beaucoup dessus. |
| `internal` | package-private, ou package `…internal…` + `@API(status = INTERNAL)` (apiguardian) + règles ArchUnit | `internal` Kotlin = visibilité **module** ; package-private Java = visibilité **package** → réorganisation de packages nécessaire. JPMS rarement adopté par les bibliothèques Spring Boot. |
| `by lazy { }` | `SingletonSupplier` (Spring), idiome *holder*, double-checked locking | `lazy` est synchronisé par défaut : garder cette garantie si plusieurs threads y accèdent. |
| délégation `: I by delegate` | délégation explicite, méthode par méthode | `OutboxEventMulticaster` délègue `ApplicationEventMulticaster`. |
| fonctions d'extension | méthodes `static` dans une classe utilitaire finale | `JdbcTimeExtensions`, `StringExtensions`. |
| types fonction `() -> T`, `(A) -> B`, `() -> Unit` | `Supplier<T>`, `Function<A,B>`, `Runnable`, ou `@FunctionalInterface` dédiée | Pour une SPI publique, une interface fonctionnelle nommée est plus lisible et plus stable. |
| `fun interface` | `@FunctionalInterface interface` | |
| `?.`, `?.let`, `?:` | `if` explicite ; `Optional` en valeur de retour seulement | Pas d'`Optional` en champ, paramètre ou chemin chaud. |
| `require` / `check` / `error` / `checkNotNull` | `IllegalArgumentException` / `IllegalStateException`, `Objects.requireNonNull`, `Assert` de Spring | Garder les mêmes types d'exception : des tests et des utilisateurs peuvent en dépendre. |
| `when` | `switch` expression (enums, chaînes) ; `instanceof` avec pattern (16+) | Patterns de type dans `switch` : Java 21. |
| `lock.withLock { }` | `lock.lock(); try { … } finally { lock.unlock(); }` | |
| `@Synchronized` | méthode `synchronized` | Voir §5 (threads virtuels). |
| `Unit` | `void` | |
| templates de chaînes | concaténation, `String.formatted`, placeholders SLF4J `{}` | Ne pas formater les messages de log à l'avance. |
| `KClass<*>`, `T::class` | `Class<?>`, `X.class`, `obj.getClass()` | Supprimer `kotlin-reflect` si plus utilisé. |
| `kotlin.uuid.Uuid.generateV7()` | générateur UUIDv7 (RFC 9562) interne ou bibliothèque (ex. `java-uuid-generator`) | Pas de générateur v7 dans le JDK 17/21 ; vérifier pour la cible. Ajouter une dépendance à une bibliothèque est une décision. |
| `@OpenForProxy` + plugin `kotlin-spring` (all-open) | rien : les classes Java sont ouvertes par défaut | Les classes à proxifier ne doivent simplement pas être `final`. |
| `listOf` / `mapOf` / `setOf` | `List.of`, `Map.of`, `Set.of`, `List.copyOf` | `Map.of`/`Set.of` ont un ordre d'itération **non spécifié** et refusent `null`. |
| `mutableMapOf` / `mutableSetOf` / `toSet()` / `associateWith` | `LinkedHashMap` / `LinkedHashSet` | Voir §2 : l'ordre d'insertion est conservé en Kotlin. |
| `sortedBy`, `groupBy`, `associate`, `sumOf`… | Streams ou boucles | Dans le chemin chaud, une boucle simple est souvent plus claire et moins coûteuse. |

## 2. Pièges de sémantique

Ces écarts compilent sans erreur mais changent le comportement. Vérifie-les à chaque traduction.

1. **Ordre d'itération.** `mutableMapOf()`, `mutableSetOf()`, `toSet()`, `associateWith`, `groupBy`
   produisent des `LinkedHashMap` / `LinkedHashSet`. Les remplacer par `HashMap`, `HashSet`, `Map.of`
   ou `Collectors.toSet()` rend l'ordre aléatoire. Ce repo s'appuie sur un ordre déterministe
   (découverte des handlers, création d'un record par handler, ordre des instrumentations).
2. **Exceptions *checked*.** Kotlin n'en a pas : `Future.get()`, `Method.invoke`, `Thread.sleep`
   les laissent remonter telles quelles. En Java, il faut les attraper ou les envelopper — et le type
   d'exception vu par `OutboxRetryPolicy` (exceptions retryables / non retryables, prédicat) peut alors
   changer. Déballe `InvocationTargetException` et `ExecutionException` exactement comme aujourd'hui,
   et teste la classification du retry avant et après.
3. **Interruption.** Quand on attrape `InterruptedException`, restaurer le drapeau
   (`Thread.currentThread().interrupt()`), comme le code Kotlin actuel le fait déjà.
4. **Égalité.** `==` Kotlin = `equals` ; `===` = identité. Une traduction littérale de `==` en `==`
   Java sur des objets est un bogue.
5. **Nullabilité.** Les paramètres non nuls Kotlin sont vérifiés à l'entrée des méthodes publiques
   (`Intrinsics.checkNotNullParameter`). En Java cette vérification disparaît : ajouter
   `Objects.requireNonNull` aux frontières publiques si le comportement « échec immédiat » compte.
6. **Arithmétique et types.** `Int`/`Long` Kotlin = `int`/`long` ; attention aux conversions implicites
   et aux types nullables (`Int?` = `Integer`, *unboxing* susceptible de lever `NullPointerException`).
7. **Initialisation.** L'ordre d'initialisation des propriétés et blocs `init` Kotlin suit l'ordre du
   source ; reproduire cet ordre dans les constructeurs Java (`OutboxRecord` décode sa clé dans `init`).
8. **Valeurs par défaut des interfaces.** Les méthodes par défaut des interfaces Kotlin (ex.
   `OutboxInstrumentation`, `OutboxRecordRepository.countByStatuses`) doivent rester des `default`
   Java pour ne pas casser les implémenteurs existants.

## 3. Compatibilité de l'API publique

- **Mesurer avant / après.** Générer une empreinte de l'API actuelle (japicmp ou Revapi sur les JAR
  publiés, ou le *binary-compatibility-validator* Kotlin) puis comparer à chaque module migré.
- **Utilisateurs Java** : la migration supprime les artefacts Kotlin visibles (`Companion`,
  `Function0`, `KClass`, classes `*Kt`). C'est un gain, mais chaque signature qui change est une
  rupture binaire : la documenter et la regrouper dans une version qui l'autorise
  (politique de support du projet).
- **Utilisateurs Kotlin** : annoter avec JSpecify (`@NullMarked` dans `package-info.java`,
  `@Nullable` là où `null` est permis), comme Spring Framework 7. Kotlin 2.x lit ces annotations et
  conserve des types non nuls (vérifier le mode strict/avertissement de la version de Kotlin des
  utilisateurs). Sans annotations, les utilisateurs Kotlin reçoivent des types plateforme `T!`.
- **SPI avec types fonction** : remplacer `() -> Unit` par `Runnable` change la signature à
  implémenter → rupture de source pour les implémenteurs Kotlin d'`OutboxInstrumentation`. Options :
  accepter la rupture dans une version majeure, ou introduire une nouvelle SPI et déprécier l'ancienne.
- **Perte d'ergonomie Kotlin** : arguments nommés/par défaut, `copy()`, déstructuration. Si elle
  compte, envisager un petit module d'extensions Kotlin facultatif (`namastack-outbox-kotlin`).
- **Tests de contrat** : les tests Java d'interop existants (`namastack-outbox-api/src/test/java`,
  `namastack-outbox-core/src/test/java`) et les exemples Java (`namastack-outbox-examples/*-java*`)
  doivent compiler et passer sans modification.

## 4. Configuration Spring Boot

- Les `@ConfigurationProperties` acceptent des `record` (binding par constructeur, `@DefaultValue`
  pour les défauts) ou des classes à setters. `OutboxProperties` est aujourd'hui une `data class`
  à `var` convertie en `OutboxRuntimeSettings` : choisir explicitement, en gardant les **noms de
  propriétés** et les **valeurs par défaut** à l'identique.
- Métadonnées : le projet maintient `META-INF/spring-configuration-metadata.json` à la main. Avec
  `spring-boot-configuration-processor` en Java, ce fichier est généré ; les compléments manuels
  passent alors dans `META-INF/additional-spring-configuration-metadata.json`.
- Les fichiers `META-INF/spring/…AutoConfiguration.imports` et `META-INF/namastack/*.imports`
  référencent des noms de classes : les garder synchronisés si des classes changent de package.
- `@AutoConfiguration(before/after = …)` et les conditions (`@ConditionalOnSingleRuntimeMode`, etc.)
  se traduisent à l'identique ; tester avec `ApplicationContextRunner`.

## 5. Concurrence

- Le repo prévoit déjà des exécuteurs à **threads virtuels**. Sur JDK 21 à 23, un thread virtuel qui
  bloque dans un bloc `synchronized` épingle son thread porteur ; le JDK 24 lève cette limite
  (JEP 491). Avec une cible Java 21, préférer `ReentrantLock` à `synchronized` autour d'opérations
  bloquantes.
- Traduire les algorithmes concurrents (`ContinuousKeyDispatcher`, `SchedulerLifecycle`,
  `PartitionCoordinator`, `OutboxCompletionBatcher`) **ligne à ligne d'abord**, avec les mêmes tests,
  avant toute amélioration : les erreurs de traduction y sont silencieuses.
- `@Volatile` → `volatile` ; `AtomicReference.updateAndGet` identique.

## 6. Tests pendant la migration

- Garder les tests Kotlin comme filet de sécurité : ils testent indifféremment du code Kotlin ou Java.
  MockK sait simuler des classes Java finales ; Mockito 5 aussi (*inline mock maker* par défaut).
- Migrer les tests ensuite, ou les garder en Kotlin si l'équipe l'accepte : c'est un choix à faire
  explicitement (impact sur l'outillage Kotlin dans le build).
- Avant de traduire une classe sans tests suffisants, écrire des tests de caractérisation.
- Pistes utiles : ArchUnit (frontières de modules et packages `internal`), tests de propriétés
  (jqwik) pour le hachage et la répartition des partitions, PIT (mutation testing) sur la chaîne de
  processeurs et le retry.

## 7. Outillage de build

| Aujourd'hui (Kotlin) | Équivalent Java |
|---|---|
| ktlint | Spotless + google-java-format ou palantir-java-format |
| detekt (`detekt.yml`) | Error Prone + NullAway (JSpecify), éventuellement Checkstyle / PMD |
| Dokka → Javadoc | tâche `javadoc` standard (le plugin vanniktech publie le JAR Javadoc) |
| `kotlin-spring` (all-open) | inutile |
| `jackson-module-kotlin` (`compileOnly`) | à garder optionnel : les utilisateurs Kotlin en ont besoin pour leurs payloads |
| `kotlin("jvm")` par module | à retirer module par module quand il ne reste ni source ni test Kotlin |

Coexistence dans un module : sources Java dans `src/main/java`, Kotlin dans `src/main/kotlin` ;
le compilateur Kotlin voit les sources Java et le compilateur Java voit les classes Kotlin compilées,
ce qui permet une migration classe par classe.

## 8. Si la cible est relevée à Java 21 ou 25

- **21** : `switch` avec patterns de type et de record (exhaustivité sur les `sealed`), *sequenced
  collections* (`getFirst`, `reversed`), threads virtuels finalisés.
- **25** : `ScopedValue` finalisé (alternative à `ThreadLocal` pour propager un contexte de
  traitement), améliorations des threads virtuels (épinglage sur `synchronized` levé dès le JDK 24).
  La *structured concurrency* est encore en preview : ne pas la recommander pour une bibliothèque.
- Rappeler à chaque fois le coût : relever la version minimale d'une bibliothèque exclut les
  utilisateurs restés sur une version antérieure ; Spring Boot 4 n'exige que Java 17.
