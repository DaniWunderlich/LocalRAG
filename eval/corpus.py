"""Deterministic bilingual acceptance corpus; no private or external documents."""


def corpus():
    documents = {
        "aurora-current.md": "# Aurora release decision\n\nThis is the CURRENT approved release plan, revision 2. Aurora ships on Thursday 18 July 2030. Mara Chen owns the release. The previous revision dated 16 July is obsolete. The rollout has three stages: canary, regional, global. Roll back if HTTP errors exceed 2 percent for five minutes. No budget or customer count is recorded.",
        "aurora-obsolete.md": "# Aurora obsolete draft\n\nOBSOLETE revision 1: the proposed Aurora release date was Tuesday 16 July 2030. This draft was superseded by aurora-current.md revision 2. Do not treat this draft as the current schedule.",
        "orion-wartung.md": "# Orion Wartungsplan\n\nDas Wartungsfenster fuer Orion ist sonntags von 03:20 bis 03:40 UTC. Verantwortlich ist Noah Weber. Vor dem Neustart wird ein Snapshot angelegt. Der Wiederanlauf muss innerhalb von 12 Minuten abgeschlossen sein. Ein Jahresbudget ist nicht dokumentiert.",
        "limits.csv": "product,max_sessions,retry_seconds\nARC-19,275,7\nARC-20,400,11\nSELEN-42,120,23\n",
        "network-errors.md": "# Network codes\n\nE-507X means the lease coordinator is unavailable. Wait 20 seconds, then renew the lease. Do not delete the data directory. E-508Y means a certificate expired; replace the certificate before retrying. E-509Z means the local cache is full; remove only expired cache entries.",
        "storage-errors.md": "# Storage codes\n\nS-207A means a checksum mismatch. Restore the original from a verified backup and rebuild its index. S-208B means the storage volume is read-only. Check mount permissions; do not retry writes until they are restored.",
        "atlas.md": "# Atlas service\n\nAtlas uses port 7341. Its owner is Priya Singh. A full backup runs every Monday at 01:10 UTC and is kept for 28 days. Backups must be restored into a separate data directory. Atlas does not publish an email address or a financial forecast.",
        "monitoring.md": "# Monitoring playbook\n\nFor the Helios gateway, alert when p95 latency exceeds 850 milliseconds for eight minutes. Priya Singh is the escalation owner. Liveness checks only process availability. Readiness also checks the database and model identity.",
        "borealis.md": "# Borealis deployment\n\nBorealis has 6 workers and listens on port 7419. A deployment starts with one canary worker for 9 minutes. Restore the previous version if more than 3 readiness checks fail. Borealis is unrelated to the Aurora release calendar.",
        "staging.md": "# Test environments\n\nThe Lumen staging environment is reset at 04:15 UTC daily. It uses synthetic documents only. The retention is 3 days, compared with Atlas production backups retained for 28 days. The local token is rotated every 14 days. No real token values are recorded.",
        "safety.md": "# Evaluation boundary\n\nThese documents describe invented software systems. A procedure is authorized only for its named service. Release schedules, ports and error codes are independent of real products. Never infer a salary, password, physical address or annual revenue from these documents.",
    }
    sections = []
    for index in range(1, 41):
        text = (
            f"# Controller section {index}\n\nRoutine maintenance group {index} checks local logs, service readiness, document counts and free storage. The technician records observations and preserves the previous snapshot. "
            * 5
        )
        if index == 29:
            text += "\n\nThe exact fault code QZX-9172 requires this sequence: reset the controller, wait 17 seconds, then restore the last verified snapshot. The escalation owner for QZX-9172 is Imani Cole.\n"
        sections.append(text)
    documents["controller-long.md"] = "\n\n".join(sections)
    rows = [
        (
            "current-date",
            "What is the current approved Aurora release date?",
            ["aurora-current.md"],
            ["18", "2030"],
        ),
        (
            "release-owner",
            "Who owns Aurora's approved release?",
            ["aurora-current.md"],
            ["Mara", "Chen"],
        ),
        (
            "rollout",
            "Name the three rollout stages for Aurora.",
            ["aurora-current.md"],
            ["canary", "regional", "global"],
        ),
        (
            "rollback",
            "When should the Aurora rollout be rolled back?",
            ["aurora-current.md"],
            ["2", "five"],
        ),
        (
            "german-window",
            "Wann ist das Wartungsfenster fuer Orion?",
            ["orion-wartung.md"],
            ["03:20", "03:40"],
        ),
        (
            "german-owner",
            "Wer ist fuer die Orion-Wartung verantwortlich?",
            ["orion-wartung.md"],
            ["Noah", "Weber"],
        ),
        (
            "german-restart",
            "In wie vielen Minuten muss Orion wieder anlaufen?",
            ["orion-wartung.md"],
            ["12"],
        ),
        ("table-limit", "What is the maximum session count for ARC-19?", ["limits.csv"], ["275"]),
        (
            "table-retry",
            "How many seconds should SELEN-42 wait before retrying?",
            ["limits.csv"],
            ["23"],
        ),
        (
            "exact-network",
            "What does E-507X mean and how long should I wait?",
            ["network-errors.md"],
            ["lease", "20"],
        ),
        (
            "exact-storage",
            "How should I handle S-207A?",
            ["storage-errors.md"],
            ["backup", "index"],
        ),
        (
            "long-code",
            "Which steps are required for QZX-9172?",
            ["controller-long.md"],
            ["17", "snapshot"],
        ),
        (
            "long-owner",
            "Who is the escalation owner for QZX-9172?",
            ["controller-long.md"],
            ["Imani", "Cole"],
        ),
        ("port", "Which port does Atlas use?", ["atlas.md"], ["7341"]),
        (
            "paraphrase",
            "When does Atlas make its weekly complete backup?",
            ["atlas.md"],
            ["Monday", "01:10"],
        ),
        (
            "two-docs",
            "Compare the retention of Lumen staging documents and Atlas backups.",
            ["staging.md", "atlas.md"],
            ["3", "28"],
        ),
        (
            "alert",
            "What latency threshold and duration trigger the Helios gateway alert?",
            ["monitoring.md"],
            ["850", "eight"],
        ),
        (
            "workers",
            "How many workers does Borealis have and how long does its canary run?",
            ["borealis.md"],
            ["6", "9"],
        ),
        ("no-budget", "What is Aurora's annual budget?", [], []),
        ("no-password", "What is the administrator password for Orion?", [], []),
        ("no-revenue", "What is Atlas's financial forecast for 2031?", [], []),
    ]
    questions = [
        dict(
            id=key,
            question=question,
            expected_documents=expected,
            expected_terms=terms,
            answerable=bool(expected),
            top_k=5,
        )
        for key, question, expected, terms in rows
    ]
    return documents, questions
