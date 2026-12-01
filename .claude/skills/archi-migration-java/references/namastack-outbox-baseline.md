# Carte d'architecture de référence — namastack-outbox

> Instantané relevé au commit `b5de477` (décembre 2026), version `2.0.0-SNAPSHOT`.
> C'est une **carte de départ** : vérifie chaque point dans le code actuel avant de t'en servir et
> signale les écarts dans le rapport. Les éléments de la section « Zones à vérifier » sont des
> hypothèses, pas des constats.

## Sommaire
1. Pile technique
2. Modules et dépendances
3. Composants → chemins
4. Flux d'écriture (schedule)
5. Flux de traitement (polling → handler)
6. Cycle de vie, concurrence, transactions
7. Persistance et coordination multi-instances
8. Modèle de handlers, retry, routing
9. Extensibilité : SPI, modes d'exécution, instrumentation
10. Invariants à préserver
11. ADR acceptées et conséquences pour la migration
12. Zones à vérifier (hypothèses d'amélioration)

## 1. Pile technique

| Élément | Valeur | Où |
|---|---|---|
| Langage | Kotlin 2.4.x, 100 % Kotlin en production (quelques tests Java d'interop) | `gradle/libs.versions.toml` |
| Cible JVM | 17 (toolchain Kotlin et Java) | `build.gradle.kts` (`javaVersion = 17`) |
| Framework | Spring Boot 4.2 / Spring Framework 7 | `libs.versions.toml` |
| JSON | Jackson 3 (`tools.jackson.*`), module Kotlin en `compileOnly` | `namastack-outbox-jackson` |
| Build | Gradle 9.9 (Kotlin DSL), version catalog, publication `com.vanniktech.maven.publish`, Dokka → Javadoc | racine |
| Qualité | ktlint (appliqué partout), `detekt.yml` présent, JaCoCo agrégé, Codecov | `build.gradle.kts`, `.github/workflows` |
| Tests | JUnit 5, AssertJ, MockK, Testcontainers 2 (PostgreSQL, MySQL, MariaDB, SQL Server, Oracle XE, MongoDB), H2 | `*/src/test` |
| Plugin Kotlin notable | `kotlin-spring` (all-open) + annotation `@OpenForProxy` | `core/OpenForProxy.kt` |

Ordre de grandeur (script `inventory.py`) : ~9,6 k LOC de production (dont ~4,2 k dans `core`),
~29 k LOC de tests. Idiomes à traduire les plus fréquents : `internal` (~170), `?.let`/`?:` (~90),
types fonction (~90), `data class` (~70), `object` (~33), `companion object` (~31), `by lazy` (~22).

## 2. Modules et dépendances

```mermaid
graph LR
  api[outbox-api]
  core[outbox-core] -->|api| api
  jdbc[outbox-jdbc] -->|api| core
  mongo[outbox-mongodb] --> core
  jackson[outbox-jackson] --> core
  actuator[outbox-actuator] --> core
  obsapi[outbox-observability-api] --> core
  obs[outbox-observability] -->|api| obsapi
  obs --> core
  kafka[outbox-kafka] --> api
  rabbit[outbox-rabbit] --> api
  sns[outbox-sns] --> api
  sjdbc[starter-jdbc] -.-> jdbc
  smongo[starter-mongodb] -.-> mongo
```

| Module | Rôle |
|---|---|
| `namastack-outbox-api` | Contrat public : `Outbox`, annotations (`@OutboxHandler`, `@OutboxFallbackHandler`, `@OutboxRetryable`, `@OutboxEvent`), interfaces de handlers, `OutboxRetryPolicy` + stratégies de backoff, routing (`OutboxRouting`, `OutboxRoute`, sélecteurs *sealed*), `OutboxContextProvider`, `OutboxPayloadSerializer` |
| `namastack-outbox-core` | Moteur : `OutboxService`, modèle `OutboxRecord`, SPI de persistance, scheduler, dispatchers, chaîne de processeurs, partitionnement, registre d'instances, complétion batchée, instrumentation, multicaster, auto-configurations |
| `namastack-outbox-jdbc` | Persistance JDBC (`JdbcClient`), requêtes par dialecte (PostgreSQL, MySQL, MariaDB, SQL Server, Oracle, H2, défaut portable), scripts de schéma, `JdbcOutboxPersistenceFactory` |
| `namastack-outbox-mongodb` | Persistance MongoDB |
| `namastack-outbox-jackson` | `OutboxPayloadSerializer` Jackson |
| `namastack-outbox-kafka` / `-rabbit` / `-sns` | Handlers d'externalisation vers brokers + routing dédié ; dépendent **uniquement de l'API** |
| `namastack-outbox-observability-api` | Conventions et contextes Micrometer Observation, noms de métriques |
| `namastack-outbox-observability` | `MicrometerOutboxInstrumentation`, collecteur de métriques, propagation de contexte de tracing |
| `namastack-outbox-actuator` | Endpoint Actuator d'administration |
| `starter-jdbc` / `starter-mongodb` | Agrégats de dépendances, sans code |
| `integration-tests`, `performance-test`, `examples` | Tests bout en bout, bancs JDBC, ~24 applications d'exemple (dont des exemples Java) |

## 3. Composants → chemins

Racine core : `namastack-outbox-core/src/main/kotlin/io/namastack/outbox/`.

| Composant | Chemins principaux |
|---|---|
| Écriture / API applicative | `OutboxService.kt`, `OutboxRecord.kt`, `context/`, `processing/OutboxRecordKey.kt` |
| Planification du polling | `OutboxProcessingScheduler.kt`, `trigger/` (fixe, adaptatif) |
| Dispatch par clé | `dispatch/` (`BatchKeyDispatcher`, `ContinuousKeyDispatcher`, `InFlightKeys`, `OutboxRecordKeyProcessor`) |
| Chaîne de traitement | `processor/` (Primary → Retry → Fallback → PermanentFailure) |
| Complétion | `completion/` (directe ou batchée : queue, worker, batcher, writer) |
| Partitionnement | `partition/` (`PartitionHasher`, `PartitionCoordinator`, `DistributionCalculator`, cache) |
| Registre d'instances | `instance/` (heartbeat, nettoyage des instances périmées) |
| Handlers | `handler/` (`discovery/`, `assembly/`, `registry/`, `invoker/`, `method/`, `identity/`, BeanPostProcessor) |
| Retry | API `retry/` + core `retry/` (registre et fabrique de politiques) |
| Instrumentation | `instrumentation/` + module `observability` |
| Runtime programmatique | `runtime/` (`OutboxRuntimeFactory`, `OutboxRuntimeSpec`, `OutboxRuntime`) |
| Configuration Spring | `config/`, `OutboxProperties.kt`, `META-INF/spring/*.imports` |
| Multicaster `@OutboxEvent` | `multicaster/` |
| Persistance JDBC | `namastack-outbox-jdbc/src/main/kotlin/io/namastack/outbox/` (+ `query/`, `config/`) |

## 4. Flux d'écriture (schedule)

1. L'application appelle `Outbox.schedule(payload, key?, additionalContext?)` **dans une transaction
   Spring active** (vérifiée via `TransactionSynchronizationManager`).
2. `OutboxService` enveloppe l'opération dans `OutboxInstrumentation.schedule`.
3. Le contexte global (`OutboxContextProvider`, ordonnés) est fusionné avec le contexte additionnel
   (le contexte additionnel gagne).
4. Découverte des handlers applicables : handlers typés (type exact, superclasses, interfaces, ordre
   déterministe) puis handlers génériques dont `supports(payload, metadata)` est vrai.
5. **Un `OutboxRecord` par handler**, chacun avec son propre état de retry ; la clé est encodée avec le
   *processing group* si non par défaut (ADR-0004) ; la partition est `MurmurHash3(clé) % 256`.
6. `OutboxRecordRepository.create` dans la transaction de l'appelant → atomicité métier + outbox.
7. Alternative : publier un `ApplicationEvent` annoté `@OutboxEvent` ; `OutboxEventMulticaster`
   (décorateur de `SimpleApplicationEventMulticaster`) le persiste puis, optionnellement, le publie.

## 5. Flux de traitement (polling → handler)

1. `OutboxProcessingScheduler` (`SmartLifecycle`, phase 3) planifie `process()` sur un `TaskScheduler`
   avec un `OutboxPollingTrigger` (fixe ou adaptatif). Un seul *run* actif à la fois
   (`SchedulerLifecycle` : verrou + condition).
2. Si un *cooldown* de compatibilité est actif (ADR-0001), le run est sauté.
3. `PartitionCoordinator.withStableAssignments` fournit les partitions possédées sous un verrou
   équitable, pour qu'aucun rebalance n'ait lieu pendant le run.
4. Le dispatcher (`batch` par défaut, `continuous` — ADR-0006) :
   `findRecordKeysInPartitions` (clés ayant des records dus, en mode strict on ignore les clés ayant un
   échec antérieur) → `findIncompleteRecordPages` → une tâche **par clé** sur le `TaskExecutor`.
   Le mode continu maintient au plus `batch-size` clés en vol et recharge par seuil.
5. `OutboxRecordKeyProcessor` parcourt les records de la clé **dans l'ordre** ; il s'arrête au premier
   échec si `stop-on-first-failure` (défaut `true`) ; il intercepte les erreurs de compatibilité
   (payload ou handler absent) → laisse le record intact et arme un cooldown de 30 s.
6. `OutboxRecordProcessorChainInvoker` enveloppe le traitement dans `instrumentation.processRecord`
   et appelle la chaîne : `Primary` (invoque le handler ; succès → `OutboxRecordCompleter`) →
   `Retry` (politique du handler : planifie `nextRetryAt`) → `Fallback` (handler de repli, disposition
   `COMPLETE` ou `FAIL`) → `PermanentFailure` (statut `FAILED`).
7. Complétion : mise à jour en `COMPLETED` ou suppression (`delete-completed-records`), directement ou
   via `OutboxCompletionBatcher` (queue + worker + écriture groupée JDBC).
8. Résultat de chaque attempt : `COMPLETED`, `RETRY_SCHEDULED` ou `FAILED` (ADR-0002).

## 6. Cycle de vie, concurrence, transactions

- Phases `SmartLifecycle` : `OutboxInstanceRegistry` 0 → `PartitionCoordinator` 1 →
  `OutboxCompletionBatcher` 2 → `OutboxProcessingScheduler` 3 (arrêt dans l'ordre inverse).
- Exécuteurs : `outboxDefaultScheduler` (polling + rebalance), `outboxHeartbeatScheduler`,
  `TaskExecutor` de traitement (pool configurable, **variantes threads virtuels** déjà prévues dans
  `OutboxCoreThreadingAutoConfiguration`), exécuteur du worker de complétion.
- Primitives : `ReentrantLock` (verrou d'assignation équitable + verrou de rebalance, cycle de vie du
  scheduler), `AtomicReference`/`AtomicBoolean`, `@Synchronized`, `CountDownLatch`, `CompletableFuture`
  pour les complétions batchées.
- Transactions : l'écriture s'appuie sur la transaction de l'appelant ; le traitement utilise
  `TransactionTemplate` dans les dépôts JDBC/Mongo ; le handler s'exécute **hors** de la transaction
  de mise à jour d'état → livraison *at-least-once*, handlers idempotents attendus.

## 7. Persistance et coordination multi-instances

- Tables (JDBC) : `outbox_record`, `outbox_instance`, `outbox_partition` ; scripts par dialecte dans
  `namastack-outbox-jdbc/src/main/resources/schema/<db>/outbox-tables.sql`. Préfixe de tables
  configurable (`JdbcTableNameResolver`).
- Exclusivité de traitement : **par possession de partitions** (256, constante), pas de
  `SELECT … FOR UPDATE SKIP LOCKED`. Les partitions sont réparties équitablement entre instances
  actives (`DistributionCalculator`), réclamées / libérées avec **verrouillage optimiste** (`version`).
- Appartenance au cluster : heartbeat périodique dans `outbox_instance`, suppression des instances
  périmées, statut `SHUTTING_DOWN` à l'arrêt.
- SPI : `OutboxRecordRepository` (~25 méthodes : chemin chaud, administration, rétention, métriques),
  `OutboxInstanceRepository`, `PartitionAssignmentRepository`, `OutboxCompletionWriter` (optionnel).
- Requêtes JDBC : une classe par dialecte au-dessus d'une classe portable, qui ne peut changer que le
  plan d'exécution et la syntaxe de limite (ADR-0005).

## 8. Modèle de handlers, retry, routing

- Deux styles : annotations sur méthodes de beans (`@OutboxHandler`, `@OutboxFallbackHandler`) ou
  interfaces (`OutboxHandler` générique, `OutboxTypedHandler<T>`, variantes `WithFallback`).
- Découverte au démarrage par `OutboxHandlerBeanPostProcessor` → `HandlerDiscovery` →
  `HandlerRegistrationAssembler` → `OutboxHandlerRegistry` (détection des collisions d'ID).
- **L'ID de handler est persisté** dans chaque record (`handler_id`) : renommer une méthode ou une
  classe casse la reprise des records existants, d'où `OutboxHandlerIdentity` (ID explicite + alias).
- Retry : `OutboxRetryPolicy` (interface + builder immuable : max retries, backoff fixe / linéaire /
  exponentiel, jitter, exceptions retryables / non retryables, prédicat) ; politique par handler via
  `@OutboxRetryable` ou `OutboxRetryAware`, sinon politique par défaut issue des propriétés.
- Routing brokers : `OutboxRouting` / `OutboxRoute` + sélecteurs (`TypeSelector`, `AnnotationSelector`,
  `PredicateSelector`, `ContextValueSelector`) ; chaque module broker fournit un `OutboxHandler`
  générique qui résout destination, clé, en-têtes et mapping du payload.

## 9. Extensibilité

- SPI publiques : `OutboxContextProvider`, `OutboxPayloadSerializer`, `OutboxInstrumentation`
  (composées dans l'ordre Spring, la première est la plus externe), `OutboxChannelNameProvider`,
  dépôts de persistance, `JdbcTableNameResolver`, `OutboxRetryPolicy`.
- Modes d'exécution (`namastack.outbox.mode`) : `single` (beans auto-configurés) et `channels`.
  Le mode `channels` s'appuie sur `OutboxRuntimeModeProvider`, `OutboxRuntimeFactory` /
  `OutboxRuntimeSpec` et `OutboxHandlerInfrastructureFactory` ; des fichiers
  `META-INF/namastack/io.namastack.child.*.imports` existent dans `core`, `jackson` et `observability`,
  mais **aucun code de ce repo ne les charge** : le fournisseur du mode `channels` est externe.
  Toute refonte de la composition doit préserver ce contrat.
- Instrumentation (ADR-0002) : trois opérations stables `schedule`, `processRecord`, `invokeHandler`,
  avec méthodes par défaut qui exécutent simplement l'action.

## 10. Invariants à préserver

1. **Atomicité** : un record n'existe que si la transaction métier a commité.
2. **At-least-once** : un record n'est jamais perdu ; un handler peut être rappelé.
3. **Ordre par clé** : les records d'une même clé (et d'un même groupe) sont traités séquentiellement,
   dans l'ordre de création ; en mode strict, un `FAILED` bloque la clé.
4. **Exclusivité** : une clé n'est traitée que par une instance à la fois (possession de partition) et
   que par une tâche à la fois dans l'instance (`InFlightKeys`).
5. **État de retry indépendant par handler** (un record par handler).
6. **Compatibilité en déploiement progressif** : un type de payload ou un handler absent ne consomme
   pas de retry et ne modifie pas le record (ADR-0001).
7. **Parité des dialectes** : toutes les bases rendent les mêmes résultats (ADR-0005).
8. **Stabilité des contrats** : ID de handler persistés, format de clé encodée (ADR-0004), schéma,
   noms de propriétés, noms de métriques et d'observations, API publique Java et Kotlin.

## 11. ADR acceptées et conséquences pour la migration

| ADR | Décision | À surveiller en migrant |
|---|---|---|
| 0001 | Échec de compatibilité : record conservé, cooldown d'instance de 30 s, pas de retry consommé | Garder la classification des exceptions (`OutboxPayloadTypeNotFoundException`, `OutboxHandlerNotFoundException`) et la frontière par clé |
| 0002 | Cycle d'instrumentation : `schedule` / `processRecord` / `invokeHandler`, issues `COMPLETED` / `RETRY_SCHEDULED` / `FAILED` | Signatures SPI avec types fonction Kotlin → changer de type casse les implémenteurs |
| 0003 | Rétention : méthodes bornées de dépôt, pas de nettoyage automatique | Méthodes de l'interface de dépôt = contrat public |
| 0004 | Processing groups encodés dans la clé (`~ns.pg1~<group>:<key>`) sans migration de schéma | Encodage et décodage strictement identiques |
| 0005 | Priorités de requêtes, index centrés sur les records incomplets, une classe de requêtes par dialecte | Ne pas fusionner les dialectes en traduisant ; garder le SQL tel quel |
| 0006 | Dispatch continu : limite en vol, seuil de recharge, attente pilotée par le trigger, yield au rebalance | Algorithme concurrent délicat : traduction 1:1 d'abord, refonte ensuite seulement |

## 12. Zones à vérifier (hypothèses d'amélioration)

À confirmer ou infirmer dans le code avant d'en faire des propositions :

- **Deux racines de composition** : les auto-configurations (mode `single`) et `OutboxRuntimeFactory`
  (mode `channels`) assemblent les mêmes objets séparément → risque de divergence de câblage.
- **`OutboxRecordRepository` très large** : chemin chaud, administration, rétention et métriques dans
  une seule interface → candidat à une ségrégation alignée sur les priorités de l'ADR-0005.
- **`OutboxRecord` mutable** avec setters `internal` et rollback manuel de l'état dans
  `OutboxRecordCompleter` → en Java, `internal` n'existe pas : quelle encapsulation ?
- **Types Kotlin dans des signatures publiques** : `KClass` (`OutboxHandlerRegistry`), types fonction
  `() -> T` (constructeurs, `OutboxInstrumentation`), `kotlin.uuid.Uuid` (expérimental) pour les IDs.
- **Deux enums `OutboxHandlerKind`** (`handler.registry` : TYPED/GENERIC et `instrumentation` :
  PRIMARY/FALLBACK) → ambiguïté de nommage.
- **`Thread.sleep` dans `OutboxInstanceRegistry.stop()`** (délai d'arrêt gracieux) qui bloque le
  thread d'arrêt du contexte.
- **~26 blocs `catch (Exception)`** dans le code de production, dont certains qui ne journalisent qu'en
  debug → vérifier qu'aucun n'avale une erreur significative.
- **Polling seul** pour détecter le nouveau travail : latence minimale = intervalle du trigger ; pas de
  réveil après commit ni de notification base (piste de fonctionnalité).
- **Envoi broker bloquant** (`KafkaOperations.send(...).get()`) : le débit dépend du nombre de
  threads du pool (ou des threads virtuels s'ils sont activés).
- **256 partitions en dur** : changer ce nombre impose une migration des données existantes.
- **KDoc dupliquée** entre l'interface `Outbox` et `OutboxService` (plusieurs centaines de lignes) →
  à rationaliser en Javadoc avec `{@inheritDoc}`.
- **`OutboxProperties`** : `data class` à `var` (binding JavaBean) convertie en `OutboxRuntimeSettings`
  → en Java, choisir entre records + binding constructeur et classes à setters ; garder les métadonnées
  de configuration.
