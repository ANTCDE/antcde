# @antcde/vue-utils — Comms Documentation

## Overview

`@antcde/vue-utils` provides client-side and host-side helpers for ANT OS communication via `@antcde/connect-ts`.

It wraps the low-level Comms protocol into Vue-friendly reactive APIs with automatic lifecycle management and OS toolbar/context bridging.

**This document covers:**

- `useCommsClient`
- `useCommsHost`
- `useCommsInjection`
- Hotkey → client.signal mapping
- Toolbar sync mechanics
- Host/Client responsibilities
- Required behaviours for compatible SDKs / AI tools

---

## 1. useCommsClient(connectConfig, hotkeyTransform?)

### Purpose

Used inside an **ANT App iframe**.

Creates a Comms client using `newCommsClient()` and exposes:

- Reactive context
- Reactive toolbar
- Reactive locales
- Reactive appState
- Hotkey → client.signal integration
- Cleanup on component unmount

### Signature (Logical)

```typescript
function useCommsClient(
  connectOptions: NewCommsClientOptions['connect'],
  hotkeyTransform?: (event: any) => any | Promise<any>
): AntCommsClient;
```

### Returned Structure

```typescript
interface AntCommsClient {
  // Raw comms client (minus overridden props)
  signal(payload: any): any;
  unsubscribe(): void;
  [otherRawFields: string]: any;

  // Vue-friendly wrappers:
  context: Ref<Record<string, any>>;
  toolbar: {
    title: ComputedRef<string>;
    searchEnabled: ComputedRef<boolean>;
    search: Ref<string>;
    menu: ComputedRef<any[]>;
    isLoading: ComputedRef<boolean>;
  };
  locales: Ref<{ availableLocales: string[]; locale?: string }>;
  appState: ComputedRef<any>;
}
```

### Behaviour

#### 1. Creates a raw client

```javascript
const client = newCommsClient({
  parent: window.parent,
  connect: connectOptions
});
```

#### 2. Context binding

- Subscribes to `client.context` (an RxJS observable).
- Copies updates into `ref({})`.
- Exposed as `comms.context`.

#### 3. App state binding

- Reads initial `client.appState.get()`.
- Creates a ComputedRef:
  - **get**: `() => appStateRef.value`
  - **set**: `value => client.appState.set(value)`

#### 4. Locales binding

- Subscribes to `client.locales` → updates `comms.locales`.

#### 5. Toolbar binding

`comms.toolbar` wraps the internal toolbar state:

| Property | Getter Source | Setter Behaviour |
|----------|---------------|------------------|
| `title` | `client.toolbar.get().title` | Merges new title |
| `searchEnabled` | `client.toolbar.get().search.enabled` | Toggles search.enabled |
| `menu` | `client.toolbar.get().menu` | Updates menu array |
| `isLoading` | `client.toolbar.get().isLoading` | Updates loading flag |

Additionally:

- `search` is a writable `ref<string>`.
- It syncs from OS → app via `debounce(300ms)`.

#### 6. Hotkey → client.signal mapping

Described in detail in **section 3**.

#### 7. Cleanup

On component unmount:

```javascript
client.unsubscribe();
```

---

## 2. useCommsHost(options)

### Purpose

Used in **ANT OS** (the main shell).

It:

- Hosts the app iframe
- Bridges app ↔ OS toolbar
- Bridges app ↔ OS context
- Bridges app ↔ OS locales
- Bridges app ↔ OS appState
- Manages connection initialization

### Signature (Logical)

```typescript
function useCommsHost(options: {
  context: Record<string, Ref<any>>;
  toolbar: {
    title: Ref<string>;
    searchEnabled: Ref<boolean>;
    search: Ref<string>;
    menu: Ref<any[]>;
    isLoading: Ref<boolean>;
  };
  [extra: string]: any; // e.g. connect config
}): {
  context: typeof options.context;
  toolbar: typeof options.toolbar;
  client: Ref<HTMLIFrameElement|null>;
  appState: ComputedRef<any>;
  isConnectionInitialized: Ref<boolean>;
  unsubscribe(): void;
  signal(payload: any): any;
  closed: boolean;
};
```

### Behaviour

#### 1. Context bridging (OS → app)

- Creates a `BehaviorSubject({})`
- Watches each `Ref` in `options.context`
- Merges updates and pushes them to host → app

#### 2. Iframe → app window bridging

- Watches `client.value` (iframe ref)
- Extracts `iframe.contentWindow`
- Produces an RxJS observable (`windowChanges`)

#### 3. Locale bridging

- Reads from `vue-i18n` (locale, availableLocales)
- Subject updated via `watchDebounced`
- Passed to comms host as `locales`

#### 4. Creates host

```javascript
const host = newCommsHost({
  ...options,
  contextChanges,
  windowChanges,
  locales
});
```

#### 5. Toolbar sync (two-way)

**App → OS**

Via:

```javascript
host.toolbar.subscribe(toolbarState => {
  toolbar.title.value = toolbarState.title;
  toolbar.searchEnabled.value = toolbarState.search.enabled;
  toolbar.search.value = toolbarState.search.input ?? '';
  toolbar.menu.value = toolbarState.menu;
  toolbar.isLoading.value = toolbarState.isLoading;
});
```

**OS → App**

Via debounced watch:

```javascript
watchDebounced(toolbar.search, val => host.toolbar.set.search(val));
```

#### 6. AppState bridging

ComputedRef:

- **get**: value from host
- **set**: `host.appState.set(value)`

Also watches `host.appState.changes`.

#### 7. Connection initialization

Updates a `Ref<boolean>` depending on host readiness.

#### 8. Cleanup

On unmount:

```javascript
host.unsubscribe();
```

---

## 3. Hotkey Mapping → client.signal

The client binds OS-style keyboard behaviours using `@vueuse/core`.

Each hotkey emits an event object which (optionally transformed) is sent via:

```javascript
client.signal(event)
```

### Hotkey → Event Map

| Hotkey | Event Payload |
|--------|---------------|
| **Shift x2** (double tap) | `{ overlay: { action: true } }` |
| **Ctrl + H** | `{ navigate: { to: 'OS.dash' } }` |
| **Ctrl + Shift + I** | `{ immersive: { mode: 'toggle' } }` |
| **Ctrl + Shift + O** | `{ notifications: { action: 'toggle' } }` |
| **Ctrl + Shift + P** | `{ notepad: { action: 'toggle' } }` |
| **Ctrl + /** | `{ hotkeys: { action: 'toggle' } }` |
| **Ctrl + 1 … 9, 0** | `{ navigate: { to: { favorite: N } } }` |

*Where N is index (0–9).*

---

## 4. useCommsInjection(namespace = 'comms')

### Purpose

Creates a lazy singleton comms instance for the whole Vue app using DI.

### Usage Example

```javascript
const { provideComms } = useCommsInjection();

const app = createApp(App);
provideComms(app);   // Registers comms singleton provider
app.mount('#app');
```

```javascript
const { injectComms } = useCommsInjection();
const comms = injectComms();   // The AntCommsClient instance
```

### Behaviour

- Uses internal `useSingleton`
- Lazily initializes `useCommsClient()`
- Automatically unsubscribes on app unmount

---

## 5. Responsibilities for Compatible SDKs / AI Tools

Any tool duplicating this behaviour must:

### A. Implement the comms client wrapper

- Reactive context, locales, appState, toolbar
- Preserve raw comms methods (signal, notifications, etc.)

### B. Implement the hotkey → signal pipeline

- Exactly as mapped above.

### C. Implement the host wrapper

- contextChanges
- windowChanges
- toolbar sync (bidirectional)
- locales sync
- appState sync
- Connection initialization detection

### D. Implement DI wrapper

- Lazy creation
- Provide/inject access
- Automatic cleanup on unmount

---

## 6. High-Level Client/Host Flow

```
┌─────────────────────────────────────────────────────────────┐
│                         OS Host                              │
│                                                              │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐     │
│  │ OS Context   │  │ OS Toolbar   │  │ I18N Locales │     │
│  │    Refs      │  │    Refs      │  │              │     │
│  └──────┬───────┘  └──────┬───────┘  └──────┬───────┘     │
│         │                  │                  │              │
│         └──────────────────┴──────────────────┘              │
│                            │                                 │
│                   ┌────────▼─────────┐                      │
│                   │  newCommsHost    │                      │
│                   └────────┬─────────┘                      │
└────────────────────────────┼──────────────────────────────┘
                             │
                    ┌────────▼─────────┐
                    │   postMessage    │
                    │   communication  │
                    └────────┬─────────┘
                             │
┌────────────────────────────▼──────────────────────────────┐
│                      Iframe App                            │
│                                                            │
│                   ┌────────────────┐                      │
│                   │ useCommsClient │                      │
│                   └────────┬───────┘                      │
│                            │                               │
│         ┌──────────────────┼──────────────────┐           │
│         │                  │                  │            │
│  ┌──────▼───────┐  ┌──────▼──────┐  ┌───────▼──────┐    │
│  │   Toolbar    │  │   Context   │  │   Locales    │    │
│  │   Wrapper    │  │     Ref     │  │     Ref      │    │
│  └──────────────┘  └─────────────┘  └──────────────┘    │
│                                                            │
│                   ┌────────────────┐                      │
│                   │    AppState    │                      │
│                   └────────────────┘                      │
└───────────────────────────────────────────────────────────┘
```

**Flow Description:**

1. **OS Host** manages context, toolbar, and locale refs
2. `newCommsHost` bridges these to the iframe via postMessage
3. **Iframe App** uses `useCommsClient` to receive updates
4. Client exposes reactive wrappers for toolbar, context, locales, and appState
5. Bidirectional sync keeps OS and App in sync

---

## Summary

`@antcde/vue-utils` provides a complete communication bridge between ANT OS and hosted apps:

- **Client side** (`useCommsClient`): Reactive Vue wrappers around comms protocol
- **Host side** (`useCommsHost`): Manages iframe lifecycle and bidirectional state sync
- **Hotkeys**: Pre-configured keyboard shortcuts that signal to the OS
- **DI**: Singleton injection pattern for app-wide comms access

All reactive bindings use Vue 3's Composition API with automatic cleanup, making it simple to build ANT-compatible applications.