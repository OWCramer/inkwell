// Prints this RunPod pod's public UDP mappings as "private public" lines.
// Uses the pod-scoped RUNPOD_API_KEY that RunPod injects (GraphQL API; the REST
// host is not resolvable from inside pods). Exits 1 until mappings exist.
const q = `{ pod(input:{podId:"${process.env.RUNPOD_POD_ID}"}) { runtime { ports { isIpPublic privatePort publicPort type } } } }`;
const res = await fetch("https://api.runpod.io/graphql", {
  method: "POST",
  headers: { "content-type": "application/json", authorization: `Bearer ${process.env.RUNPOD_API_KEY}` },
  body: JSON.stringify({ query: q }),
  signal: AbortSignal.timeout(10000),
});
const ports = (await res.json())?.data?.pod?.runtime?.ports ?? [];
const udp = ports.filter((p) => p.type === "udp" && p.isIpPublic);
if (!udp.length) process.exit(1);
for (const p of udp) console.log(`${p.privatePort} ${p.publicPort}`);
