import { Suspense } from "react";

import { TestView } from "@/components/test-view";

// The analysis ID is read inside <Suspense>, so the page shell can be prerendered.
export default function TestPage({ params }: PageProps<"/a/[id]/test">) {
  return (
    <Suspense fallback={<p className="p-6 text-sm text-muted">Loading the test…</p>}>
      <WithId params={params} />
    </Suspense>
  );
}

async function WithId({ params }: { params: PageProps<"/a/[id]/test">["params"] }) {
  const { id } = await params;
  return <TestView id={id} />;
}
