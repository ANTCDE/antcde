# ANT Comms Toolbar System Documentation

## Overview

The ANT Comms Toolbar system enables communication between iframe-embedded applications and the host ANT OS environment. It provides a standardized way for apps to control toolbar elements like title, search functionality, menu items, and loading states.

## Architecture

The toolbar system operates through a reactive communication layer using RxJS observables. Apps running in iframes can modify toolbar state, which is synchronized with the host OS. The host can also push toolbar state changes back to apps.

### Key Components

- **Client Side (useCommsClient)**: Vue composable for iframe apps
- **Host Side (useCommsHost)**: Vue composable for the OS host
- **Toolbar State**: Reactive object containing title, search, menu, and loading properties

## Toolbar State Structure

```typescript
interface Toolbar {
  title?: string;
  search: {
    enabled: boolean;
    input: string;
  };
  menu: ToolbarItem[];
  isLoading: boolean;
}

interface ToolbarItem {
  icon: string;
  title: string;
  disabled?: boolean;
  onClick?: () => void;
}
```

## Client Side API (useCommsClient)

### Toolbar Reactive Properties

The `toolbar` object provides reactive Vue refs for all toolbar properties:

```typescript
const { toolbar } = useCommsClient();

// Reactive refs that sync with host
toolbar.title.value = "My App Title";
toolbar.searchEnabled.value = true;
toolbar.search.value; // Current search input
toolbar.menu.value = [{ icon: "mdi-plus", title: "Add Item" }];
toolbar.isLoading.value = false;
```

### Internal Implementation

The client maintains reactive state that synchronizes with the host through observables. Changes to these refs trigger updates to the underlying RxJS observable system.

## Host Side API (useCommsHost)

### Toolbar Synchronization

The host receives toolbar state changes from connected apps and can push updates back:

```typescript
const host = useCommsHost({
  // ... other config
  toolbar: {
    title: ref("Default Title"),
    searchEnabled: ref(false),
    search: ref(""),
    menu: ref([]),
    isLoading: ref(false)
  }
});

// Host can observe toolbar changes
host.toolbar.subscribe(toolbarState => {
  console.log("Toolbar updated:", toolbarState);
});

// Host can set search value
host.toolbar.set.search("new search term");
```

## State Synchronization Flow

### App → Host Updates

1. App modifies reactive toolbar properties (e.g., `toolbar.title.value = "New Title"`)
2. Vue reactivity triggers watcher
3. Client calls `toolbar.set()` with merge function
4. State patches are sent to host via postMessage
5. Host updates its toolbar observable
6. Host UI reflects changes

### Host → App Updates

1. Host receives toolbar state from other sources (OS, other apps)
2. Host pushes new state through toolbar observable
3. Client receives state via postMessage
4. Client updates reactive refs
5. App UI reflects changes

## Toolbar Methods

### client.toolbar.get()

Retrieves the current toolbar state synchronously:

```typescript
const currentState = client.toolbar.get();
// Returns: { title: string, search: { enabled: boolean, input: string }, menu: ToolbarItem[], isLoading: boolean }
```

### client.toolbar.set()

Merges partial state updates:

```typescript
// Set complete state
client.toolbar.set({
  title: "New Title",
  search: { enabled: true, input: "" },
  menu: [],
  isLoading: false
});

// Merge with function (recommended)
client.toolbar.set(state => ({
  ...state,
  title: "Updated Title"
}));
```

### Merging Logic

The SET operation performs deep merging:

1. **Title**: Direct string replacement
2. **Search**: Merges `enabled` and `input` properties
3. **Menu**: Replaces entire array of ToolbarItem objects
4. **isLoading**: Direct boolean replacement

## Search Input Debouncing

Search input from apps is debounced to prevent excessive updates:

- **Debounce Delay**: 300ms
- **Implementation**: Uses `watchDebounced` from @vueuse/core
- **Trigger**: Changes to `toolbar.search.value` in client apps
- **Effect**: Host receives debounced search updates via `host.toolbar.set.search()`

## Reactive Vue Wrapper

The toolbar provides reactive Vue refs that automatically sync:

```typescript
// These are reactive and sync bidirectionally
const title = toolbar.title; // Ref<string | undefined>
const searchEnabled = toolbar.searchEnabled; // Ref<boolean>
const search = toolbar.search; // Ref<string>
const menu = toolbar.menu; // Ref<ToolbarItem[]>
const isLoading = toolbar.isLoading; // Ref<boolean>
```

## Code Examples

### Iframe App Usage

```typescript
<template>
  <div>
    <input v-model="toolbar.search" placeholder="Search..." />
    <button @click="addMenuItem">Add Menu Item</button>
    <button @click="setLoading">Set Loading</button>
  </div>
</template>

<script setup lang="ts">
import { useCommsClient } from '@antcde/vue-utils';

const { toolbar } = useCommsClient();

// Reactive binding - changes sync to host automatically
const addMenuItem = () => {
  toolbar.menu.value = [
    ...toolbar.menu.value,
    {
      icon: 'mdi-plus',
      title: 'New Item',
      onClick: () => console.log('Clicked!')
    }
  ];
};

const setLoading = () => {
  toolbar.isLoading.value = true;
  // Simulate async operation
  setTimeout(() => {
    toolbar.isLoading.value = false;
  }, 2000);
};
</script>
```

### Host Environment Usage

```typescript
<template>
  <iframe ref="client" :src="appUrl" />
  <div class="toolbar">
    <h1>{{ toolbar.title }}</h1>
    <input
      v-if="toolbar.searchEnabled"
      v-model="toolbar.search"
      @input="onSearchInput"
    />
    <div class="menu">
      <button
        v-for="item in toolbar.menu"
        :key="item.title"
        :disabled="item.disabled"
        @click="item.onClick"
      >
        {{ item.title }}
      </button>
    </div>
    <div v-if="toolbar.isLoading" class="spinner">Loading...</div>
  </div>
</template>

<script setup lang="ts">
import { useCommsHost } from '@antcde/vue-utils';
import { ref } from 'vue';

const client = ref();
const toolbar = {
  title: ref('Default App'),
  searchEnabled: ref(false),
  search: ref(''),
  menu: ref([]),
  isLoading: ref(false)
};

const host = useCommsHost({
  connect: myConnectInstance,
  addNotification: (notification) => {
    // Handle notifications
  },
  toolbar,
  notepad: myNotepadInstance,
  context: {
    user: ref(null),
    license: ref(null),
    // ... other context
  }
});

// Watch for toolbar changes from apps
host.toolbar.subscribe(state => {
  console.log('App updated toolbar:', state);
});

const onSearchInput = () => {
  // Search input is debounced automatically
  // Additional logic can be added here
};
</script>
```

## Observables from newCommsClient()

The client exposes several observables:

- `client.toolbar`: Observable<Toolbar> - Toolbar state changes
- `client.context`: Observable<Context> - OS context changes
- `client.appState`: Observable<string> - App state changes
- `client.locales`: Observable<LocaleData> - Locale changes

## Observables from newCommsHost()

The host exposes:

- `host.toolbar`: Observable<Toolbar> - Toolbar state from connected apps
- `host.isConnectionInitialized`: Observable<boolean> - Connection status
- `host.appState.changes`: Observable<string> - App state changes

## Best Practices for AI Tools

### Implementing Toolbar Behavior

1. **Use Reactive Refs**: Always use the reactive refs provided by `useCommsClient().toolbar` rather than direct observable manipulation.

2. **Debounce Search**: The system automatically debounces search input. Avoid additional debouncing in app code.

3. **Menu Item Handlers**: Menu item `onClick` functions are called in the host context. Ensure any app-specific logic is handled via signals or other communication channels.

4. **State Merging**: Use functional updates with `toolbar.set(state => ({ ...state, ...changes }))` to ensure proper merging.

5. **Error Handling**: Toolbar operations are generally safe, but apps should handle cases where the host may not support certain features.

6. **Performance**: Avoid rapid successive updates to toolbar state. Use batching or debouncing for frequent changes.

### Host-Defined Behavior

Some aspects are controlled by the host OS:

- **Menu Rendering**: The host determines how menu items are displayed and handles click events.
- **Search UI**: The host controls the search input appearance and positioning.
- **Loading Indicators**: The host decides how to display loading states.
- **Layout Constraints**: Toolbar space and available features may vary by host implementation.

### Testing Considerations

- Test with actual iframe embedding scenarios
- Verify state synchronization in both directions
- Test debouncing behavior with rapid input changes
- Ensure menu items work correctly across iframe boundaries
- Validate behavior when host rejects or modifies toolbar updates
