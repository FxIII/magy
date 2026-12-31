from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .launcher import LaunchTarget, open_workspace_in_iterm2, resolve_cwd, run_resume_in_current_terminal
from .ollama import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, OllamaError, analyze_conversation
from .scoring import ScoringConfig, score_all
from .source import DEFAULT_AGY_DIR, load_conversations
from .state import DEFAULT_STATE_PATH, StateStore
from .tui import AgyTrackApp


def _cmd_open(args: argparse.Namespace) -> int:
    store = StateStore(Path(args.state_file))
    query = args.workspace.strip().lower()

    ws = None
    if query.isdigit():
        ws = store.workspace_by_index(int(query))
    if ws is None:
        for candidate in store.workspaces:
            if candidate.id.lower() == query or candidate.name.lower() == query:
                ws = candidate
                break

    if ws is None:
        print(f"Workspace non trovato: {args.workspace}", file=sys.stderr)
        print("Workspace disponibili:", ", ".join(f"[{i}] {w.name} ({w.id})" for i, w in enumerate(store.workspaces)), file=sys.stderr)
        return 1

    convs = {c.conversation_id: c for c in load_conversations(Path(args.agy_dir))}
    targets: list[LaunchTarget] = []
    for cid in store.kept_ids_for_workspace(ws.id):
        conv = convs.get(cid)
        entry = store.entries.get(cid)
        if conv is None:
            continue
        title = (entry.custom_title.strip() if entry and entry.custom_title.strip() else conv.display_title)
        targets.append(
            LaunchTarget(
                conversation_id=cid,
                title=title,
                cwd=resolve_cwd(conv, entry),
                is_running=conv.is_running,
            )
        )

    if not targets:
        print(f"Nessuna sessione conservata nel workspace '{ws.name}'.")
        return 0

    opened, skipped, err = open_workspace_in_iterm2(targets, skip_running=not args.force)
    if err:
        print(f"Errore apertura iTerm2: {err}", file=sys.stderr)
        return 1

    print(f"Workspace '{ws.name}': aperte {opened} tab in iTerm2 (saltate già running: {skipped}).")
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    store = StateStore(Path(args.state_file))
    convs = load_conversations(Path(args.agy_dir))
    scored = score_all(convs, store.entries, config=ScoringConfig())

    kept = [s for s in scored if s.bucket == "kept"]
    sugg = [s for s in scored if s.bucket == "suggested"]
    recent = [s for s in sugg if s.is_recent]
    hist = [s for s in sugg if not s.is_recent]
    other = [s for s in scored if s.bucket == "other"]

    print(f"Totale top-level: {len(scored)}")
    print(f"  Conservate:     {len(kept)}")
    print(f"  Suggerite:      {len(sugg)}  (recenti <=48h: {len(recent)}, storiche: {len(hist)})")
    print(f"  Altro/rumore:   {len(other)}")
    if sugg:
        print("\nTop 10 suggerite:")
        for s in sugg[:10]:
            c = s.conversation
            print(f"  [{s.score:5.1f}] ({c.step_count:3d} step) {c.display_title[:55]}  [{', '.join(s.reasons)}]")
    return 0


def _cmd_enrich(args: argparse.Namespace) -> int:
    store = StateStore(Path(args.state_file))
    agy_dir = Path(args.agy_dir)
    convs = load_conversations(agy_dir)
    scored = score_all(convs, store.entries, config=ScoringConfig())

    scope = args.scope
    if scope == "kept":
        targets = [s for s in scored if s.bucket == "kept"]
    elif scope == "suggested":
        targets = [s for s in scored if s.bucket == "suggested"]
    elif scope == "active":
        targets = [s for s in scored if s.bucket in ("kept", "suggested")]
    else:
        targets = list(scored)

    if args.limit > 0:
        targets = targets[: args.limit]

    if not targets:
        print(f"Nessuna sessione da analizzare nello scope '{scope}'.")
        return 0

    analyzed = 0
    skipped = 0
    for idx, sc in enumerate(targets, start=1):
        conv = sc.conversation
        cached = store.get_ai_analysis(conv.conversation_id)
        if not args.force and cached is not None and cached.analyzed_step_count >= conv.step_count:
            skipped += 1
            continue
        print(
            f"[{idx}/{len(targets)}] Analisi ({args.ollama_model}): {conv.display_title[:55]}...",
            flush=True,
        )
        try:
            result = analyze_conversation(
                conv,
                agy_dir=agy_dir,
                model=args.ollama_model,
                base_url=args.ollama_url,
            )
        except OllamaError as exc:
            print(f"Errore: {exc}", file=sys.stderr)
            return 1
        store.set_ai_analysis(conv.conversation_id, result)
        analyzed += 1
        print(f"    -> {result.title}  [{result.suggested_status or '-'}]", flush=True)

    print(f"Completato: {analyzed} analizzate, {skipped} già aggiornate in cache.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="magy",
        description="Traccia, seleziona e riprendi conversazioni agy e workspace iTerm2.",
    )
    parser.add_argument(
        "--agy-dir",
        default=str(DEFAULT_AGY_DIR),
        help="Directory dati di antigravity-cli (default: ~/.gemini/antigravity-cli)",
    )
    parser.add_argument(
        "--state-file",
        default=str(DEFAULT_STATE_PATH),
        help="File JSON di stato di agy-track (default: ~/.config/agy-track/state.json)",
    )
    parser.add_argument(
        "--ollama-model",
        default=DEFAULT_OLLAMA_MODEL,
        help=f"Modello Ollama locale per analisi AI (default: {DEFAULT_OLLAMA_MODEL})",
    )
    parser.add_argument(
        "--ollama-url",
        default=DEFAULT_OLLAMA_URL,
        help=f"URL server Ollama locale (default: {DEFAULT_OLLAMA_URL})",
    )

    sub = parser.add_subparsers(dest="command")
    p_open = sub.add_parser("open", help="Apri un workspace in iTerm2 (una tab per sessione)")
    p_open.add_argument("workspace", help="Indice, ID o nome del workspace")
    p_open.add_argument("--force", action="store_true", help="Apri anche sessioni già RUNNING")

    sub.add_parser("stats", help="Mostra statistiche programmatiche sul pregresso")

    p_enrich = sub.add_parser("enrich", help="Analizza sessioni in batch con Ollama (salva in cache)")
    p_enrich.add_argument(
        "--scope",
        choices=("kept", "suggested", "active", "all"),
        default="kept",
        help="Quali sessioni analizzare (default: kept)",
    )
    p_enrich.add_argument("--force", action="store_true", help="Rianalizza anche se già in cache")
    p_enrich.add_argument("--limit", type=int, default=0, help="Limite massimo di sessioni (0 = tutte)")

    args = parser.parse_args(argv)

    if args.command == "open":
        return _cmd_open(args)
    if args.command == "stats":
        return _cmd_stats(args)
    if args.command == "enrich":
        return _cmd_enrich(args)

    last_cid: str | None = None
    while True:
        app = AgyTrackApp(
            agy_dir=Path(args.agy_dir),
            state_path=Path(args.state_file),
            initial_cid=last_cid,
            ollama_model=args.ollama_model,
            ollama_url=args.ollama_url,
        )
        target = app.run()
        if target is None:
            break
        last_cid = target.conversation_id
        run_resume_in_current_terminal(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
