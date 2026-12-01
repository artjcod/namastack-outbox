# Patterns à détecter et leviers d'amélioration

Deux usages : en phase 1, reconnaître les patterns et juger leur mise en œuvre ; en phases 2 et 4,
générer des alternatives argumentées. Chaque levier indique quand il est pertinent **et** quand il ne
l'est pas : une alternative sans contre-indication n'est pas une analyse.

## Sommaire
1. Catalogue de patterns (signaux, emplacement connu, questions d'évaluation)
2. Leviers d'amélioration propres à un outbox
3. Leviers de design généraux
4. Grille d'évaluation d'une alternative

## 1. Catalogue de patterns

| Pattern | Signaux dans le code | Où dans ce repo (à vérifier) | Questions d'évaluation |
|---|---|---|---|
| Transactional Outbox | écriture dans une table outbox dans la transaction métier, relais asynchrone | `OutboxService`, dépôts, scheduler | Atomicité garantie ? Que se passe-t-il si le relais plante après l'envoi mais avant la mise à jour d'état ? |
| Chain of Responsibility | classe abstraite avec `next`, `handleNext` | `processor/` | La chaîne est-elle figée ou extensible ? Chaque maillon a-t-il une seule responsabilité ? |
| Strategy | interface + implémentations choisies par configuration | triggers, dispatchers (`batch`/`continuous`), backoff, requêtes par dialecte, sérialiseur | Le choix est-il fait à un seul endroit ? Ajouter une stratégie impose-t-il de modifier un `when` ? |
| Factory / Static Factory | `*Factory`, `create(...)`, `object` | `OutboxRuntimeFactory`, `OutboxKeyDispatcherFactory`, `JdbcOutboxRecordQueriesFactory`, `OutboxPollingTriggerFactory` | Doublon avec la configuration Spring ? |
| Builder (immuable) | méthodes qui retournent une nouvelle instance | `OutboxRetryPolicy.Builder`, `OutboxRecord.Builder` | Validation à chaque étape ou au `build()` ? |
| Registry | maps d'ID → objet, enregistrement au démarrage | `OutboxHandlerRegistry`, `OutboxFallbackHandlerRegistry`, `OutboxRetryPolicyRegistry` | Thread-safety après démarrage ? Détection des collisions ? |
| Decorator / Interceptor | méthode qui reçoit une `action` à exécuter | `OutboxInstrumentation`, `CompositeOutboxInstrumentation`, `OutboxEventMulticaster` | Ordre de composition explicite ? Exceptions propagées sans altération ? |
| Composite | liste d'implémentations exposée comme une seule | `CompositeOutboxInstrumentation`, collecte des `OutboxContextProvider` | Comportement si un élément échoue ? |
| Repository + Mapper (Data Mapper) | `*Repository`, `*Entity`, `*EntityMapper` | modules `jdbc`, `mongodb` | Le domaine dépend-il de la persistance ? L'interface de dépôt est-elle trop large ? |
| Ports & Adapters (hexagonal) | API/SPI dans le core, implémentations dans des modules séparés | `api` ↔ `core` ↔ `jdbc`/`mongodb`/brokers | Les dépendances pointent-elles toutes vers le domaine ? Fuite de Spring dans le domaine ? |
| Observer / Event-driven | `ApplicationEventMulticaster`, listeners | `multicaster/`, `@OutboxEvent` | Couplage au cycle d'événements Spring ? |
| Template Method | classe abstraite avec étapes redéfinies | `OutboxRecordProcessor.handle` | Héritage justifié, ou composition plus simple ? |
| Lifecycle / phases | `SmartLifecycle`, `getPhase()` | registre d'instances (0), coordinateur (1), batcher (2), scheduler (3), `OutboxRuntime` | Ordre de démarrage et d'arrêt correct en cas d'échec partiel ? |
| Partitionnement par hachage | hash de clé modulo N | `PartitionHasher` (MurmurHash3, 256) | N figé ? Répartition équitable ? Coût d'un changement ? |
| Coordination sans leader | verrouillage optimiste, heartbeat, réclamation des partitions orphelines | `PartitionCoordinator`, `OutboxInstanceRegistry` | Fenêtre de double possession lors d'un rebalance ? Horloges désynchronisées ? |
| Backpressure / polling adaptatif | délai qui double ou diminue de moitié selon le résultat | `AdaptivePollingTrigger`, `onPollResult` | Réactivité vs charge base ; comportement à vide ? |
| Group commit / write-behind | file + worker + écriture groupée | `completion/` | Garantie d'acquittement avant de libérer la clé ? Comportement à l'arrêt ? |
| Disjoncteur local | délai de refroidissement après une catégorie d'erreur | *cooldown* de compatibilité (ADR-0001) | Seuil et durée configurables ? Observabilité ? |
| Idempotence côté consommateur | en-tête d'idempotence, ID de record propagé | handlers brokers (option d'en-tête) | Documenté et activé par défaut ? |

## 2. Leviers propres à un outbox

| Levier | Alternatives | Pertinent quand | Contre-indications |
|---|---|---|---|
| **Exclusivité de traitement** | (a) possession de partitions (actuel) ; (b) `SELECT … FOR UPDATE SKIP LOCKED` par clé ou par record ; (c) bail (*lease*) en colonne sur le record | (b) instances éphémères, rebalances fréquents ; (c) besoin de reprise fine après crash | (b) pas portable partout (MongoDB, certaines versions de bases), ordre par clé plus difficile ; (c) écritures supplémentaires dans le chemin chaud (ADR-0005) |
| **Détection du nouveau travail** | (a) polling fixe/adaptatif (actuel) ; (b) réveil local après commit (`TransactionSynchronization.afterCommit`) en plus du polling ; (c) notifications base (PostgreSQL `LISTEN/NOTIFY`, *change streams* MongoDB) | latence faible recherchée sans augmenter la fréquence de polling | (b) ne réveille que l'instance qui écrit, et seulement si elle possède la partition ; (c) spécifique à une base, connexions dédiées, le polling reste nécessaire comme filet |
| **Modèle d'exécution** | pool de threads (actuel), threads virtuels (déjà prévus), exécution asynchrone non bloquante (`CompletableFuture` des clients brokers) | handlers à I/O bloquante nombreux | l'asynchrone complique l'ordre par clé et la complétion ; les threads virtuels suffisent souvent |
| **Ségrégation de la SPI de persistance** | une interface (actuel) vs interfaces par usage : chemin chaud / administration / rétention / métriques | nouveaux backends à écrire ; tests plus ciblés ; alignement sur les priorités de l'ADR-0005 | rupture pour les implémentations tierces : prévoir une interface agrégée de compatibilité |
| **Modèle d'état du record** | entité mutable (actuel) vs valeur immuable + transitions (`record` Java + `sealed` d'états) vs machine à états explicite | rendre les transitions invalides impossibles ; supprimer le rollback manuel dans le completer | allocations supplémentaires dans le chemin chaud ; changement d'API si `OutboxRecord` est exposé |
| **Racine de composition** | auto-config Spring et `OutboxRuntimeFactory` séparés (actuel) vs auto-config qui délègue à la fabrique | supprimer la divergence de câblage entre modes `single` et `channels` | ordre des beans, `@ConditionalOnMissingBean` par composant : préserver la personnalisation bean par bean |
| **Classification des échecs** | exceptions dispersées vs hiérarchie `sealed` (échec de livraison / incompatibilité / infrastructure) | rendre le traitement des erreurs exhaustif et lisible | exceptions publiques : compatibilité des `catch` côté utilisateurs |
| **Poison messages / DLQ** | fallback + `FAILED` (actuel) vs table ou topic de *dead letter* vs relance manuelle via l'Actuator | exploitation : rejouer, inspecter, purger | duplication avec la rétention (ADR-0003) |
| **Nombre de partitions** | 256 constant (actuel) vs configurable à l'initialisation | très grand nombre d'instances | changement après coup = migration de données ; garder constant après le bootstrap |
| **Sérialisation** | Jackson (actuel) vs schéma versionné (Avro/Protobuf) vs *upcasters* de payload | évolutions de schéma de payload fréquentes, déploiements progressifs | dépendances supplémentaires ; Jackson suffit souvent avec une politique de compatibilité |

## 3. Leviers de design généraux

| Levier | Quand | Attention |
|---|---|---|
| Interfaces fonctionnelles nommées au lieu de types fonction | SPI publiques traduites en Java | rupture de signature (voir `kotlin-vers-java.md` §3) |
| Objets de paramètres / builders | constructeurs à nombreux paramètres optionnels | ne pas créer de builder pour 2 paramètres |
| Packages `internal` + ArchUnit | remplacer la visibilité `internal` Kotlin | réorganisation de packages = diff important : la faire avant ou après la traduction, pas pendant |
| Records Java pour les valeurs | DTO, settings, contextes d'instrumentation | final, pas d'héritage ; pas pour les entités mutables |
| `sealed` + `switch` exhaustif | hiérarchies fermées (sélecteurs, complétions, états) | exhaustivité vérifiée à partir de Java 21 seulement |
| Javadoc unique avec `{@inheritDoc}` | documentation dupliquée interface / implémentation | garder les exemples côté interface publique |
| Supprimer les `catch (Exception)` muets | chemins où une erreur ne doit pas disparaître | certains sont voulus (robustesse du scheduler) : le dire au cas par cas |
| Remplacer `Thread.sleep` d'arrêt par une attente planifiée ou asynchrone | délai d'arrêt gracieux | le délai sert peut-être à laisser les autres instances réclamer les partitions : comprendre avant de changer |

## 4. Grille d'évaluation d'une alternative

Pour chaque solution présentée, renseigne au minimum :

| Critère | Question |
|---|---|
| Invariants | Lequel des invariants de la carte de référence est touché, et comment est-il préservé ? |
| API publique | Rupture binaire, rupture de source, ou rien ? Pour Java et pour Kotlin ? |
| Persistance | Schéma, format de clé, ID de handler, requêtes par dialecte touchés ? |
| Exploitation | Propriétés, métriques, observations, endpoint Actuator modifiés ? |
| Performance | Requêtes, écritures et allocations supplémentaires dans le chemin chaud ? |
| Testabilité | Quels tests prouvent que rien n'a régressé ? Faut-il des tests de caractérisation d'abord ? |
| Effort / risque | S / M / L ; réversible ou non ? |
| Moment | Avant, pendant ou après la migration de langage ? |
| ADR | Faut-il en écrire une, ou en remplacer une existante ? |
