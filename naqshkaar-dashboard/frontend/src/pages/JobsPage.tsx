// Every generation job, newest first. Refreshes by itself while any job is active.
import { Alert, Anchor, Center, Group, Pagination, SegmentedControl, Skeleton, Stack, Text, Title } from "@mantine/core";
import { IconAlertTriangle } from "../icons";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import JobCard from "../components/JobCard";
import { isActiveJob } from "../format";

const PAGE = 25;

export default function JobsPage() {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(1);
  const jobs = useQuery({
    queryKey: ["jobs", status, page],
    queryFn: () => api.jobs({ status: status === "all" ? undefined : status, limit: PAGE, offset: (page - 1) * PAGE }),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.items.some((j) => isActiveJob(j.status)) ? 3_000 : 15_000),
  });
  const total = jobs.data?.total ?? 0;
  return (
    <Stack gap="md" maw={980}>
      <Title order={2}>Jobs</Title>
      <SegmentedControl
        value={status}
        onChange={(v) => { setStatus(v); setPage(1); }}
        aria-label="Show jobs that are"
        data={[
          { value: "all", label: "All" },
          { value: "queued", label: "Waiting" },
          { value: "running", label: "Running" },
          { value: "uploaded", label: "Model received" },
          { value: "failed", label: "Failed" },
          { value: "cancelled", label: "Cancelled" },
        ]}
      />
      {jobs.error && <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(jobs.error as Error).message}</Alert>}
      {jobs.isPending && Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} h={90} />)}
      {jobs.data?.items.map((job) => (
        <Stack key={job.id} gap={2}>
          <JobCard job={job} showProduct />
          <Anchor component={Link} to={`/generate/${job.product_id}`} size="xs" ml="xs">Open this product</Anchor>
        </Stack>
      ))}
      {jobs.data && total === 0 && (
        <Center py="xl">
          <Text c="dimmed">{status === "all" ? "No jobs yet. Generate a model from the Generate 3D tab." : "No jobs with this status."}</Text>
        </Center>
      )}
      {total > PAGE && (
        <Group justify="flex-end">
          <Pagination value={page} onChange={setPage} total={Math.ceil(total / PAGE)} size="sm" />
        </Group>
      )}
    </Stack>
  );
}
