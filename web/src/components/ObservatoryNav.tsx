import { BOARD_LABELS, type BoardId } from "../lib/board";

export type ObservatorySection = BoardId | "results";

const SECTIONS: { id: ObservatorySection; label: string; title: string }[] = [
  {
    id: "resolver",
    label: BOARD_LABELS.resolver,
    title: "Résolutions du Résolveur",
  },
  {
    id: "atelier",
    label: BOARD_LABELS.atelier,
    title: "Missions codeur / navigateur de l’Atelier",
  },
  {
    id: "results",
    label: "Résultats",
    title: "Résultats du Résolveur (images et contexte)",
  },
];

export function ObservatoryNav({
  active,
  onSelectBoard,
  onShowResults,
}: {
  active: ObservatorySection;
  onSelectBoard: (board: BoardId) => void;
  onShowResults: () => void;
}) {
  return (
    <nav className="flex shrink-0 items-center gap-1 rounded-lg border border-ink-700/80 bg-ink-900/70 p-0.5">
      {SECTIONS.map((section) => {
        const isActive = active === section.id;
        return (
          <button
            key={section.id}
            onClick={() =>
              section.id === "results"
                ? onShowResults()
                : onSelectBoard(section.id)
            }
            className={`rounded-md px-2.5 py-1 text-[11.5px] font-medium transition active:scale-[0.97] ${
              isActive
                ? "bg-sky-500/15 text-sky-200 ring-1 ring-inset ring-sky-500/25 shadow-[inset_0_1px_0_rgba(255,255,255,0.55)]"
                : "text-slate-400 hover:bg-ink-800 hover:text-slate-200"
            }`}
            aria-pressed={isActive}
            title={section.title}
          >
            {section.label}
          </button>
        );
      })}
    </nav>
  );
}
