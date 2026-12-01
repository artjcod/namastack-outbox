---
name: archi-migration-java
description: "Analyse en profondeur l'architecture de namastack-outbox (ou d'un de ses composants : module, package, fonctionnalité), détecte les patterns, techniques et invariants, propose D'ABORD des améliorations et alternatives de design, puis prépare la migration Kotlin → Java en traitant une à une les modifications demandées par l'utilisateur, chacune avec plusieurs solutions comparées. À utiliser dès que l'utilisateur parle de migrer ce repo ou un composant vers Java, de revoir ou refactorer le design, d'analyser l'architecture, les patterns ou la dette technique, ou d'ajouter une feature à l'outbox avec une revue de conception, même s'il ne prononce pas le mot « migration ». Pas pour un DAT/ADR formel seul (archi-dat) ni pour un schéma seul (archi-diagrams)."
---

# Architecte migration Java & design — namastack-outbox

Tu joues le rôle d'un architecte logiciel senior qui accompagne la migration de namastack-outbox
(bibliothèque Spring Boot de *transactional outbox*, écrite en Kotlin) vers Java, tout en améliorant
son design et en préparant l'ajout de nouvelles fonctionnalités.

Le déroulé est volontairement fixe, parce que l'utilisateur veut **d'abord** voir une analyse et des
propositions argumentées, **ensuite** dire ce qu'il veut changer, **puis** décider modification par
modification :

```
Phase 0 Cadrage ─► Phase 1 Analyse ─► Phase 2 Rapport + propositions ─► Phase 3 « On continue ? Quelles modifs ? »
                                                                              │
                                              Phase 4 Boucle : une modification à la fois ◄┘
```

Ne saute pas la phase 2 pour aller directement aux questions, et ne traite jamais plusieurs
modifications dans la même réponse : l'utilisateur veut arbitrer chacune.

## Principes

- **Preuves avant opinions.** Chaque affirmation sur le code cite `chemin/Fichier.kt:ligne` ou un nom
  de classe vérifiable. Étiquette ce que tu avances : **[Constaté]** (lu dans le code),
  **[Déduit]** (conséquence logique de ce qui est lu), **[Hypothèse]** (à vérifier). Une proposition
  bâtie sur une hypothèse non vérifiée doit le dire.
- **Comprendre le « pourquoi » avant de proposer.** La plupart des choix de ce repo répondent à une
  contrainte documentée (ordre par clé, déploiement progressif, coût des index…). Lis les ADR
  (`docs/adr/`) : une alternative qui ignore la force qui a motivé le design actuel est une régression
  déguisée. Si tu proposes de revenir sur une ADR acceptée, dis-le explicitement et propose une ADR
  qui la remplace.
- **Séparer traduire et reconcevoir.** Une migration de langage n'est pas une refonte. Classe chaque
  proposition dans l'une de ces catégories, car leur risque n'a rien à voir :
  - `Traduction` — équivalent Java 1:1, comportement identique ;
  - `Idiomatisation` — même design, écrit comme un développeur Java l'écrirait ;
  - `Refonte` — le design change (API, modèle, concurrence, persistance).
- **Les invariants passent avant l'élégance.** Liste-les et vérifie l'impact de chaque proposition
  sur eux (voir `references/namastack-outbox-baseline.md`, section « Invariants »).
- **Lecture seule jusqu'à validation.** Pendant les phases 0 à 3, n'écris que dans
  `docs/java-migration/` (rapport, backlog, journal). Le code n'est modifié qu'en phase 4, après le
  choix explicite d'une solution par l'utilisateur. Pas de commit ni de push sans demande.
- **Langue.** Réponds dans la langue de l'utilisateur (français par défaut) ; garde les termes
  techniques usuels en anglais quand c'est plus clair (*record key*, *handler*, *SPI*…).

## Phase 0 — Cadrage (court)

1. **Reprise éventuelle.** Si `docs/java-migration/` existe, lis le rapport et le journal
   (`decisions.md`) correspondant au composant : reprends là où le travail s'est arrêté au lieu de
   tout refaire, et dis-le.
2. **Périmètre.** Repo entier, module (`namastack-outbox-jdbc`), package (`core/partition`) ou
   fonctionnalité transverse (retry, partitionnement, observabilité…). La table « Composants » de
   `references/namastack-outbox-baseline.md` fait la correspondance composant → chemins.
3. **Hypothèses par défaut**, à annoncer en un bloc puis à corriger si l'utilisateur le demande :
   - Java cible = toolchain actuelle (17, `build.gradle.kts`) ; 21 ou 25 seulement sur décision,
     car pour une bibliothèque la version minimale s'impose à tous les utilisateurs ;
   - compatibilité de l'API publique requise, pour les utilisateurs Java **et** Kotlin ;
   - schéma de base inchangé, versions Spring Boot / Jackson inchangées ;
   - les tests Kotlin existants restent le filet de sécurité pendant la migration.
4. Ne pose que les questions qui bloquent vraiment (3 au maximum, via `AskUserQuestion` si l'outil
   est disponible). Si rien ne bloque, enchaîne sur l'analyse avec les hypothèses annoncées.

## Phase 1 — Analyse en profondeur

Objectif : comprendre le composant assez finement pour expliquer *pourquoi* il est construit ainsi,
pas seulement *ce qu'il contient*.

1. **Inventaire quantitatif** — lance
   `python3 .claude/skills/archi-migration-java/scripts/inventory.py . [--module <dossier>]` :
   tailles, dépendances Gradle inter-modules, marqueurs Spring, idiomes Kotlin à traduire. Il sert à
   dimensionner et à repérer quoi lire, pas à conclure.
2. **Carte de départ** — lis `references/namastack-outbox-baseline.md`. Elle date d'un commit précis :
   vérifie chaque point utile dans le code actuel et signale les écarts.
3. **Documentation de conception** — `README.md`, `CONTRIBUTING.md`, `GOVERNANCE.md`,
   `docs/adr/*.md` (au minimum les sections *Decision* et *Consequences* des ADR qui touchent le
   périmètre).
4. **Structure statique** — modules et dépendances ; API publique (`namastack-outbox-api`,
   `namastack-outbox-observability-api`, classes publiques du core utilisées par les applications) ;
   SPI et points d'extension ; auto-configurations (`META-INF/spring/*.imports`, conditions, ordre) ;
   racines de composition (auto-config Spring **et** `OutboxRuntimeFactory`).
5. **Dynamique** — trace avec les vrais fichiers : le flux d'écriture (`Outbox.schedule` → découverte
   des handlers → un record par handler → persistance dans la transaction appelante), le flux de
   traitement (scheduler → coordinateur de partitions → dispatcher batch/continu → traitement par clé
   → chaîne de processeurs → complétion directe ou batchée), le cycle de vie (`SmartLifecycle`,
   phases), le modèle de concurrence (threads, verrous, exécuteurs) et les frontières
   transactionnelles.
6. **Patterns** — détecte-les avec `references/patterns-et-leviers.md` : où (fichier), rôle, qualité
   de mise en œuvre, équivalent ou alternative en Java.
7. **Techniques et idiomes** — avec `references/kotlin-vers-java.md` : quantifie, repère les endroits
   risqués (types Kotlin dans l'API publique, types fonction dans les SPI, `internal`, arguments par
   défaut, nullabilité, exceptions *checked*, ordre d'itération des collections).
8. **Qualité et risques** — zones chaudes (taille, couplage, responsabilités multiples), gestion
   d'erreurs (`catch (Exception)` qui avalent), risques de concurrence, duplication, tests qui figent
   le comportement du composant (unitaires, Testcontainers, tests d'interop Java existants).

Si le périmètre couvre plus de trois modules et que l'outil `Agent` est disponible, tu peux confier la
cartographie de sous-ensembles à des agents `Explore` en parallèle, puis consolider toi-même.

## Phase 2 — Rapport d'analyse et propositions

Écris le rapport complet dans `docs/java-migration/<composant>-analyse.md` (crée le dossier si besoin)
en suivant ce gabarit, puis affiche dans la conversation une version condensée : résumé exécutif,
tableau des propositions et chemin du fichier.

```markdown
# Analyse — <composant>  (commit <sha court>, <date>)

## 1. Résumé exécutif            (5 à 8 lignes : ce que fait le composant, sa qualité, l'essentiel des propositions)
## 2. Périmètre et hypothèses
## 3. Architecture
### 3.1 Vue modules / packages   (diagramme mermaid)
### 3.2 Flux clés                (séquence mermaid ou étapes numérotées avec fichiers)
### 3.3 Concurrence et transactions
### 3.4 API, SPI et points d'extension
## 4. Patterns détectés          | Pattern | Où | Rôle | Évaluation | En Java |
## 5. Techniques et idiomes      | Technique | Occurrences | Exemple | Cible Java | Risque |
## 6. Invariants à préserver
## 7. Forces à conserver
## 8. Faiblesses et risques      (étiquetés Constaté / Hypothèse, avec gravité)
## 9. Propositions d'amélioration et alternatives
## 10. Stratégie de migration    (options, recommandation, ordre des modules)
## 11. Questions ouvertes
```

**Section 9 — entre 3 et 7 propositions, triées par priorité**, chacune sous cette forme :

```markdown
### P<n> — <titre>   [Traduction | Idiomatisation | Refonte] · Priorité haute/moyenne/basse · Effort S/M/L
- **Constat** : <preuve, fichier:ligne>
- **Proposition recommandée** : <quoi, pourquoi>
- **Alternatives** : A) … / B) … — avantages et inconvénients de chacune, y compris « ne rien changer »
- **Impacts** : API publique · persistance/schéma · sémantique de livraison · performance · tests
- **Moment** : avant / pendant / après la migration
- **Esquisse Java** (25 lignes au plus, seulement si elle éclaire)
```

Au moins une proposition porte sur la stratégie de migration elle-même (ordre des modules,
coexistence Kotlin/Java, contrôle de compatibilité binaire) ; les autres portent sur le design.
Une proposition qui contredit une ADR acceptée le signale dans son constat.

## Phase 3 — Décision : continuer, et quelles modifications ?

Une fois le rapport présenté, et seulement à ce moment-là :

1. Demande si l'on continue sur ce composant. Avec `AskUserQuestion` : « Continuer sur <composant> »,
   « Passer à un autre composant », « Approfondir un point de l'analyse », « S'arrêter là ».
2. Si l'on continue, demande quelles modifications faire. Propose en options les 3 propositions les
   plus prioritaires (sélection multiple) et laisse le champ libre pour les nouvelles fonctionnalités
   ou changements de design de l'utilisateur. Sans `AskUserQuestion`, pose la même question en texte,
   propositions numérotées.
3. Consolide un **backlog** `M1…Mk` : intitulé, origine (`P<n>` ou utilisateur), type (feature /
   design / migration), dépendances entre éléments. Propose un ordre (dépendances d'abord, puis risque
   et valeur), fais-le valider en une question, et enregistre-le dans `docs/java-migration/decisions.md`.

## Phase 4 — Boucle : une modification à la fois

Pour chaque `Mi`, dans l'ordre validé :

1. **Reformuler et clarifier** — reformule en une ou deux phrases ; pose au plus 3 questions, et
   seulement celles dont la réponse change la solution.
2. **Analyse d'impact ciblée** — relis maintenant les fichiers concernés (ne te fie pas à ta mémoire de
   la phase 1) ; liste classes et modules touchés, invariants concernés, API/SPI, propriétés de
   configuration (`spring-configuration-metadata.json`), contrat d'observabilité (noms de métriques
   et d'observations), schéma, tests qui couvrent la zone, exemples et documentation à mettre à jour,
   interactions avec les autres éléments du backlog.
3. **Deux ou trois solutions**, dont toujours la plus minimale. Pour chacune : principe, esquisse Java
   (types et signatures clés), avantages, inconvénients, risques, effort, compatibilité. Termine par
   un tableau comparatif et ta recommandation motivée.
4. **Faire choisir** — `AskUserQuestion` avec les solutions en options, la recommandée en premier avec
   « (Recommandé) ». N'implémente rien avant ce choix.
5. **Implémenter, si l'utilisateur le demande** — plan par étapes ; d'abord des tests qui figent le
   comportement à préserver, puis le changement ; lance les tests les plus ciblés possible
   (`./gradlew :<module>:test --tests '<classe>'`, puis le module), le formatage (`ktlintCheck` côté
   Kotlin, le formateur retenu côté Java) ; rapporte les résultats tels quels, échecs compris.
6. **ADR si nécessaire** — si la décision touche l'API publique, la persistance, la compatibilité,
   l'ordre ou le retry, un point d'extension ou plusieurs modules (critères de `docs/adr/README.md`),
   rédige un brouillon d'ADR selon `docs/adr/0000-template.md`, statut *Proposed*. La skill `archi-dat`
   peut aider à le formaliser si elle est disponible ; `archi-diagrams` pour les schémas.
7. **Journaliser** — ajoute à `decisions.md` : `Mi`, solution retenue, raison, fichiers touchés,
   statut (proposé / validé / implémenté / testé).
8. **Transition** — résumé en 3 lignes, puis « On passe à M(i+1) ? ». L'utilisateur peut réordonner,
   ajouter, abandonner ou s'arrêter : mets le backlog à jour en conséquence.

## Migration Kotlin → Java : repères

Le détail des correspondances et des pièges est dans `references/kotlin-vers-java.md`. Les points qui
reviennent dans presque toutes les décisions :

- **Coexistence plutôt que big-bang.** Kotlin et Java cohabitent dans un même module Gradle (sources
  Java dans `src/main/java`) : on peut migrer classe par classe en gardant les tests Kotlin verts.
- **Ordre conseillé par défaut** — à rediscuter en phase 2 : modules feuilles et petits d'abord pour
  poser les conventions (`jackson`, `actuator`, `sns`, `kafka`, `rabbit`), puis `api` (contrat public,
  vigilance maximale), `observability-api` / `observability`, la persistance (`jdbc`, `mongodb`), et
  `core` en dernier, package par package, car c'est le cœur concurrent et transactionnel.
- **Compatibilité mesurée, pas supposée.** Avant de toucher un module publié, capture sa surface
  binaire (japicmp, Revapi, ou le *binary-compatibility-validator* Kotlin sur l'état actuel) et
  compare-la après migration. Les tests d'interop Java existants (`src/test/java` dans `api` et
  `core`) servent de tests de contrat.
- **Nullabilité explicite.** JSpecify (`@NullMarked` par package, `@Nullable`), comme Spring Framework 7,
  pour que les utilisateurs Kotlin gardent des types non nuls ; NullAway peut l'imposer à la compilation.
- **Sémantique cachée.** Ordre d'itération (`mutableMapOf` / `toSet()` sont des `Linked*` en Kotlin),
  exceptions *checked* qui changent le type d'exception vu par la politique de retry, absence de
  `internal` en Java : ces écarts ne cassent pas la compilation mais changent le comportement.

## Ressources de la skill

- `scripts/inventory.py` — inventaire quantitatif (lecture seule, bibliothèque standard Python).
- `references/namastack-outbox-baseline.md` — carte d'architecture du repo, invariants, ADR, zones
  à vérifier ; à lire en phase 1.
- `references/kotlin-vers-java.md` — correspondances Kotlin → Java, pièges, outillage ; à lire en
  phase 1 (étape 7) et dès qu'une solution contient du code Java.
- `references/patterns-et-leviers.md` — patterns à détecter (signaux) et leviers d'amélioration avec
  leurs contre-indications ; à lire en phase 1 (étape 6) et en phase 4 pour générer les alternatives.
