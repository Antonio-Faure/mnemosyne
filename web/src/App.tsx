import { lazy, Suspense, useEffect, useState } from "react";

import type { BoardId } from "./lib/board";

const BoardView = lazy(() =>
  import("./components/BoardView").then((module) => ({
    default: module.BoardView,
  })),
);
const ResultsView = lazy(() =>
  import("./components/ResultsView").then((module) => ({
    default: module.ResultsView,
  })),
);

type View = "boards" | "results";

function initialView(): View {
  const fromUrl = new URLSearchParams(window.location.search).get("view");
  if (fromUrl === "results") return "results";
  return "boards";
}

function ViewFallback() {
  return (
    <div className="flex h-full items-center justify-center bg-ink-950">
      <div className="flex items-center gap-2 text-[11.5px] text-slate-400">
        <span className="h-1.5 w-1.5 rounded-full bg-sky-400/70 obs-live-dot" />
        Chargement de l’observatoire…
      </div>
    </div>
  );
}

export default function App() {
  const [view, setView] = useState<View>(initialView);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (view === "results") url.searchParams.set("view", "results");
    else url.searchParams.delete("view");
    window.history.replaceState(null, "", url);
  }, [view]);

  const showBoard = (board: BoardId) => {
    const url = new URL(window.location.href);
    url.searchParams.set("board", board);
    url.searchParams.delete("view");
    window.history.replaceState(null, "", url);
    setView("boards");
  };

  return (
    <Suspense fallback={<ViewFallback />}>
      {view === "results" ? (
        <ResultsView onShowBoard={showBoard} />
      ) : (
        <BoardView onShowResults={() => setView("results")} />
      )}
    </Suspense>
  );
}
