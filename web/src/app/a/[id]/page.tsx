import { Suspense } from "react";

import { AnalysisView } from "@/components/analysis-view";

// The analysis ID is read inside <Suspense>, so the page shell can be prerendered.
export default function AnalysisPage({ params }: PageProps<"/a/[id]">) {
  return (
    <Suspense fallback={<p className="p-6 text-sm text-muted">Loading the analysis…</p>}>
      <WithId params={params} />
    </Suspense>
  );
}

async function WithId({ params }: { params: PageProps<"/a/[id]">["params"] }) {
  const { id } = await params;
  return <AnalysisView id={id} />;
}
