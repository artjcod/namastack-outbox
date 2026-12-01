#!/usr/bin/env python3
"""Inventaire quantitatif d'un repo Gradle Kotlin/Java, pour ancrer l'analyse d'architecture.

Usage : python3 inventory.py <racine-du-repo> [--module <nom>] [--include-examples] [--top 5]

Sortie : Markdown sur stdout. Bibliothèque standard uniquement, lecture seule.
Les comptages sont des heuristiques par expressions régulières : ils servent à
dimensionner et à repérer les zones à lire, pas à conclure sans lecture du code.
"""
import argparse
import os
import re
import sys
from collections import Counter, defaultdict

SKIP_DIRS = {".git", "build", ".gradle", "node_modules", "out", ".idea", "target"}

KOTLIN_IDIOMS = {
    "data class": r"\bdata class\b",
    "sealed class/interface": r"\bsealed (class|interface)\b",
    "object (singleton)": r"^\s*(internal |private |public )?object \w+",
    "companion object": r"\bcompanion object\b",
    "internal": r"\binternal\b",
    "by lazy": r"\bby lazy\b",
    "delegation (by x)": r"\)\s*:\s*\w+(<[^>]*>)?\s+by\s+\w+",
    "@JvmStatic": r"@JvmStatic\b",
    "@JvmOverloads": r"@JvmOverloads\b",
    "@JvmField": r"@JvmField\b",
    "extension fun": r"\bfun\s+(<[^>]+>\s+)?[A-Z][\w.]*(<[^>]*>)?\??\.\w+\s*\(",
    "function type param": r"\(\s*\)\s*->|\)\s*->\s*(Unit|Boolean|T\b|\w+)",
    "KClass / kotlin.reflect": r"\bKClass\b|kotlin\.reflect",
    "?.let / ?:": r"\?\.let\b|\?:",
    "withLock": r"\bwithLock\b",
    "@OptIn / Experimental": r"@OptIn\b",
    "suspend / coroutines": r"\bsuspend fun\b|kotlinx\.coroutines",
    "when expression": r"\bwhen\s*(\(|\{)",
    "fun interface": r"\bfun interface\b",
    "value class / typealias": r"\bvalue class\b|\btypealias\b",
}

SPRING_MARKERS = {
    "@AutoConfiguration": r"@AutoConfiguration\b",
    "@Configuration": r"@Configuration\b",
    "@Bean": r"@Bean\b",
    "@ConditionalOn*": r"@ConditionalOn\w+",
    "@ConfigurationProperties": r"@ConfigurationProperties\b",
    "SmartLifecycle/Lifecycle": r"\b(SmartLifecycle|Lifecycle)\b",
    "BeanPostProcessor": r"\bBeanPostProcessor\b",
    "ObjectProvider": r"\bObjectProvider\b",
    "@Transactional/TransactionTemplate": r"@Transactional\b|\bTransactionTemplate\b",
    "TaskScheduler/TaskExecutor": r"\bTask(Scheduler|Executor)\b",
    "Observation/Micrometer": r"\bObservation(Registry)?\b|\bMeterRegistry\b",
}

PUBLIC_DECL = re.compile(
    r"^(?!\s*(private|internal|protected)\b)\s*(public\s+)?(abstract\s+|open\s+|sealed\s+|data\s+|enum\s+|annotation\s+|fun\s+|final\s+|static\s+)*"
    r"(class|interface|object|record|enum|@interface)\s+([A-Z]\w*)",
    re.M,
)


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("//"))


def find_modules(root, include_examples):
    modules = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        if not include_examples and "examples" in os.path.relpath(dirpath, root):
            dirnames[:] = []
            continue
        if ("build.gradle.kts" in filenames or "build.gradle" in filenames or "pom.xml" in filenames) and os.path.isdir(
            os.path.join(dirpath, "src")
        ):
            modules.append(dirpath)
    return sorted(modules)


def module_deps(module_dir):
    for name in ("build.gradle.kts", "build.gradle"):
        path = os.path.join(module_dir, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            deps = re.findall(r"(\w+)\(\s*project\(\s*\"(:[^\"]+)\"\s*\)\s*\)", text)
            return sorted({f"{conf} {proj}" for conf, proj in deps})
    return []


def scan_module(module_dir, top):
    stats = {"main": Counter(), "test": Counter()}
    loc = {"main": 0, "test": 0}
    largest = []
    idioms = Counter()
    spring = Counter()
    public_decls = 0
    resources = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(module_dir, "src")):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        kind = "test" if f"{os.sep}test" in dirpath or "testFixtures" in dirpath else "main"
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            if fn.endswith(".imports") or fn == "spring-configuration-metadata.json" or fn.endswith(".sql"):
                if kind == "main":
                    resources.append(os.path.relpath(path, module_dir))
            ext = os.path.splitext(fn)[1]
            if ext not in (".kt", ".java"):
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
            code = strip_comments(raw)
            n = sum(1 for line in code.splitlines() if line.strip() and not line.strip().startswith("import "))
            stats[kind][ext] += 1
            loc[kind] += n
            if kind == "main":
                largest.append((n, os.path.relpath(path, module_dir)))
                public_decls += len(PUBLIC_DECL.findall(code))
                if ext == ".kt":
                    for label, pattern in KOTLIN_IDIOMS.items():
                        idioms[label] += len(re.findall(pattern, code, flags=re.M))
                for label, pattern in SPRING_MARKERS.items():
                    spring[label] += len(re.findall(pattern, code))
    largest.sort(reverse=True)
    return stats, loc, largest[:top], idioms, spring, public_decls, sorted(resources)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root")
    parser.add_argument("--module", help="limiter à un module (nom de dossier)")
    parser.add_argument("--include-examples", action="store_true")
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    modules = find_modules(root, args.include_examples)
    if args.module:
        modules = [m for m in modules if os.path.basename(m) == args.module]
        if not modules:
            sys.exit(f"Module introuvable : {args.module}")

    total_idioms = Counter()
    total_loc = Counter()
    print(f"# Inventaire — {os.path.basename(root)}\n")
    print("| Module | .kt main | .java main | LOC main | .kt test | .java test | LOC test | Décl. publiques |")
    print("|---|---|---|---|---|---|---|---|")
    details = []
    for m in modules:
        stats, loc, largest, idioms, spring, public_decls, resources = scan_module(m, args.top)
        name = os.path.relpath(m, root)
        total_idioms.update(idioms)
        total_loc["main"] += loc["main"]
        total_loc["test"] += loc["test"]
        print(
            f"| {name} | {stats['main']['.kt']} | {stats['main']['.java']} | {loc['main']} | "
            f"{stats['test']['.kt']} | {stats['test']['.java']} | {loc['test']} | {public_decls} |"
        )
        details.append((name, m, largest, idioms, spring, resources))
    print(f"\n**Total LOC (hors commentaires/imports)** : main={total_loc['main']} · test={total_loc['test']}\n")

    print("## Dépendances inter-modules (Gradle)\n")
    for name, m, *_ in details:
        deps = module_deps(m)
        print(f"- **{name}** → {', '.join(deps) if deps else '(aucune dépendance projet)'}")

    print("\n## Idiomes Kotlin à traduire (main, total)\n")
    print("| Idiome | Occurrences |\n|---|---|")
    for label in KOTLIN_IDIOMS:
        print(f"| {label} | {total_idioms[label]} |")

    print("\n## Détail par module\n")
    for name, m, largest, idioms, spring, resources in details:
        print(f"### {name}\n")
        if largest:
            print("Plus gros fichiers (LOC) : " + ", ".join(f"`{p}` ({n})" for n, p in largest))
        spring_hits = {k: v for k, v in spring.items() if v}
        if spring_hits:
            print("\nMarqueurs Spring : " + ", ".join(f"{k}={v}" for k, v in spring_hits.items()))
        idiom_hits = {k: v for k, v in idioms.items() if v}
        if idiom_hits:
            print("\nIdiomes Kotlin : " + ", ".join(f"{k}={v}" for k, v in idiom_hits.items()))
        if resources:
            print("\nRessources structurantes : " + ", ".join(f"`{r}`" for r in resources))
        print()


if __name__ == "__main__":
    main()
