// The first page: what needs a person, how the GPU computer and the prices are, and one button for everything that needs
// nobody.
import { Alert, Anchor, Badge, Button, Card, Group, Paper, SimpleGrid, Skeleton, Stack, Text, Title } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { TaskRow } from "../components/Tasks";
import WorkingList from "../components/WorkingList";
import { absoluteTime, relativeTime } from "../format";
import { IconAlertTriangle, IconCheck, IconPlayerPlay, IconPlus, IconServer } from "../icons";
import { useAct } from "../work";

const DAY = 86_400_000;

export default function HomePage() {
  const home = useQuery({ queryKey: ["home"], queryFn: api.home, refetchInterval: 15_000 });
  const act = useAct();
  const [list, setList] = useState(false);
  if (home.isPending) return <Skeleton h={420} />;
  if (home.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(home.error as Error).message}</Alert>;
  const d = home.data;
  const open = d.needs.filter((n) => n.count > 0);
  const old = d.last_price_update ? Date.now() - new Date(d.last_price_update).getTime() > 8 * DAY : true;
  return (
    <Stack gap="lg" maw={1200}>
      <Group justify="space-between">
        <Title order={2}>What needs you</Title>
        <Group gap="xs">
          <Button variant="default" component={Link} to="/products/new" leftSection={<IconPlus size={16} aria-hidden />}>Add a product</Button>
          <Button leftSection={<IconPlayerPlay size={16} aria-hidden />} loading={act.isPending}
            onClick={() => act.mutate({ run: api.goOn, done: "Working on it: pictures, cut-outs, checks and jobs" })}>
            Do everything that needs nobody
          </Button>
        </Group>
      </Group>

      {open.length === 0 ? (
        <Card withBorder p="lg">
          <Group gap="sm"><IconCheck size={22} color="var(--mantine-color-teal-6)" aria-hidden /><Text fw={600}>Nothing waits for you.</Text></Group>
        </Card>
      ) : (
        <SimpleGrid cols={{ base: 1, xs: 2, md: 3, lg: 4 }} spacing="sm">
          {open.map((n) => (
            <Card key={n.code} withBorder padding="md">
              <Stack gap={6} justify="space-between" h="100%">
                <div>
                  <Text fz={34} lh={1.1} fw={700} className="numeric">{n.count}</Text>
                  <Text size="sm">{n.label}</Text>
                </div>
                <Button component={Link} to={n.to} variant="light" size="xs">{n.button}</Button>
              </Stack>
            </Card>
          ))}
        </SimpleGrid>
      )}

      <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
        <Paper withBorder p="md">
          <Group gap={8}><IconServer size={18} aria-hidden /><Text fw={600}>GPU computer</Text>
            <Badge variant="light" color={d.gpu.online.length ? "teal" : "gray"}>{d.gpu.online.length ? "Online" : "Offline"}</Badge>
          </Group>
          <Text size="sm" c="dimmed" mt={4}>
            {d.gpu.online.map((w) => w.gpu ?? w.id).join(", ") || (d.gpu.last_seen ? `Last seen ${relativeTime(d.gpu.last_seen)}` : "Never connected")}
          </Text>
          <Anchor component={Link} to="/jobs?status=queued" size="sm">{d.gpu.waiting_jobs} job(s) wait</Anchor>
        </Paper>
        <Paper withBorder p="md">
          <Group gap={8}><Text fw={600}>Prices and stock</Text>{old && <Badge variant="light" color="orange">Old</Badge>}</Group>
          <Text size="sm" c="dimmed" mt={4} title={absoluteTime(d.last_price_update)}>Read from the stores {relativeTime(d.last_price_update)}</Text>
          <Anchor component={Link} to="/stores" size="sm">Open the stores</Anchor>
        </Paper>
        <Paper withBorder p="md">
          <Text fw={600}>In the app</Text>
          <Text size="sm" c="dimmed" mt={4}>{d.in_the_app} live{d.hidden > 0 && `, ${d.hidden} hidden`}{d.bin > 0 && ` · ${d.bin} in the bin`}</Text>
          <Anchor component={Link} to="/publish" size="sm">Open Publish</Anchor>
        </Paper>
      </SimpleGrid>

      {d.tasks.length > 0 && (
        <Paper withBorder p="md"><Stack gap="md"><Text fw={600}>Working now</Text>{d.tasks.map((t) => <TaskRow key={t.id} task={t} />)}</Stack></Paper>
      )}

      <Stack gap="sm">
        <Group justify="space-between">
          <Title order={4}>Working list ({d.working_list.products})</Title>
          <Button variant="subtle" size="compact-sm" onClick={() => setList(!list)} aria-expanded={list}>{list ? "Hide" : "Where every product is"}</Button>
        </Group>
        {d.working_list.products === 0 && (
          <Text size="sm" c="dimmed">Empty. Choose products on the <Anchor component={Link} to="/products" size="sm">Products</Anchor> page and put them on the list.</Text>
        )}
        {list && <WorkingList />}
      </Stack>
    </Stack>
  );
}
