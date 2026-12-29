import {
  ActionIcon, AppShell, Badge, Box, Burger, Button, Drawer, Group, Menu, Popover, Stack, Text, Tooltip,
  useComputedColorScheme, useMantineColorScheme,
} from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import { IconCube, IconLogout, IconMoon, IconServer, IconSun, IconUser } from "../icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";

import { api } from "../api";
import { relativeTime } from "../format";
import TasksButton from "./Tasks";

const NAV = [
  { to: "/home", label: "Home" },
  { to: "/products", label: "Products" },
  { to: "/review", label: "Review" },
  { to: "/generate", label: "Generate 3D" },
  { to: "/jobs", label: "Jobs" },
  { to: "/publish", label: "Publish" },
  { to: "/stores", label: "Stores" },
  { to: "/settings", label: "Settings" },
];

function Navigation({ onGo, vertical = false }: { onGo?: () => void; vertical?: boolean }) {
  const { pathname } = useLocation();
  return NAV.map((item) => {
    const active = pathname.startsWith(item.to);
    return (
      <Button key={item.to} component={Link} to={item.to} onClick={onGo} variant={active ? "light" : "subtle"} color={active ? undefined : "gray"}
        aria-current={active ? "page" : undefined} size={vertical ? "md" : "compact-md"} justify={vertical ? "flex-start" : undefined} px={vertical ? "md" : 8}>
        {item.label}
      </Button>
    );
  });
}

export default function Shell({ userName, children }: { userName: string; children: ReactNode }) {
  const [open, menu] = useDisclosure(false);
  return (
    <AppShell header={{ height: 60 }} padding={{ base: "sm", sm: "md" }}>
      <AppShell.Header>
        <Group h="100%" px={{ base: "sm", sm: "md" }} justify="space-between" wrap="nowrap" gap="xs">
          <Group gap="md" wrap="nowrap" style={{ minWidth: 0 }}>
            <Burger opened={open} onClick={menu.toggle} hiddenFrom="lg" size="sm" aria-label="Menu" />
            <Group gap={8} wrap="nowrap">
              <IconCube size={26} stroke={1.6} color="var(--mantine-primary-color-filled)" aria-hidden />
              <Text fw={700} className="wide-only" style={{ whiteSpace: "nowrap" }}>Naqshkaar 3D</Text>
            </Group>
            <Group gap={2} component="nav" aria-label="Main" visibleFrom="lg" wrap="nowrap"><Navigation /></Group>
          </Group>
          <Group gap={4} wrap="nowrap">
            <TasksButton />
            <WorkerStatus />
            <ColorSchemeToggle />
            <UserMenu name={userName} />
          </Group>
        </Group>
      </AppShell.Header>
      <Drawer opened={open} onClose={menu.close} size="min(300px, 80vw)" title={<Text fw={700}>Naqshkaar 3D</Text>} hiddenFrom="lg">
        <Stack gap={4} component="nav" aria-label="Main"><Navigation vertical onGo={menu.close} /></Stack>
      </Drawer>
      <AppShell.Main>{children}</AppShell.Main>
    </AppShell>
  );
}

/** Always visible: a job only runs when a worker for its engine is online. */
function WorkerStatus() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 10_000 });
  const workers = stats.data?.workers_online ?? [];
  const online = workers.length > 0;
  return (
    <Popover width={340} position="bottom-end" withArrow shadow="md">
      <Popover.Target>
        <Button
          variant="subtle"
          color={online ? "teal" : "red"}
          size="compact-sm"
          leftSection={<IconServer size={16} aria-hidden />}
          aria-label={online ? `${workers.length} GPU worker(s) online` : "No GPU worker online"}
        >
          <Box component="span" className="wide-only">
            {stats.isPending ? "Workers…" : online ? `${workers.length} worker${workers.length > 1 ? "s" : ""} online` : "No worker online"}
          </Box>
        </Button>
      </Popover.Target>
      <Popover.Dropdown>
        {online ? (
          <Stack gap="sm">
            {workers.map((w) => (
              <Stack key={w.id} gap={2}>
                <Text fw={600} size="sm">{w.id}</Text>
                <Text size="xs" c="dimmed">
                  {w.gpu_name ? `${w.gpu_name}${w.gpu_vram_gb ? ` · ${w.gpu_vram_gb} GB` : ""}` : "No GPU reported"}
                  {" · seen "}{relativeTime(w.last_seen_at)}
                </Text>
                <Group gap={4}>
                  {w.engines.map((e) => <Badge key={e} size="xs" variant="light">{e}</Badge>)}
                </Group>
              </Stack>
            ))}
          </Stack>
        ) : (
          <Stack gap={4}>
            <Text fw={600} size="sm">No GPU worker is connected</Text>
            <Text size="sm" c="dimmed">
              You can still queue jobs: they wait and start as soon as a worker for their engine connects.
              Start the worker on the GPU machine (see the dashboard README).
            </Text>
          </Stack>
        )}
      </Popover.Dropdown>
    </Popover>
  );
}

function ColorSchemeToggle() {
  const { setColorScheme } = useMantineColorScheme();
  const computed = useComputedColorScheme("light");
  const next = computed === "dark" ? "light" : "dark";
  return (
    <Tooltip label={`Switch to ${next} mode`}>
      <ActionIcon variant="subtle" color="gray" size="lg" onClick={() => setColorScheme(next)} aria-label={`Switch to ${next} mode`}>
        {computed === "dark" ? <IconSun size={18} /> : <IconMoon size={18} />}
      </ActionIcon>
    </Tooltip>
  );
}

function UserMenu({ name }: { name: string }) {
  const queryClient = useQueryClient();
  const signOut = useMutation({
    mutationFn: api.signOut,
    onSettled: () => {
      queryClient.clear();
      queryClient.setQueryData(["session"], null);
    },
  });
  return (
    <Menu position="bottom-end" withArrow>
      <Menu.Target>
        <ActionIcon variant="subtle" color="gray" size="lg" aria-label={`Signed in as ${name}`}>
          <IconUser size={18} />
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>Signed in as {name}</Menu.Label>
        <Menu.Item leftSection={<IconLogout size={16} aria-hidden />} onClick={() => signOut.mutate()}>
          Sign out
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}
