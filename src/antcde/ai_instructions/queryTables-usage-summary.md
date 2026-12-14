# queryTables Usage Summary

## Overview

The `queryTables` method is a core API function in the ANT Connect TypeScript library that allows querying multiple tables in a single request. This document summarizes how the query parameter is constructed across various applications in the codebase.

## API Definition

**Location:** `packages/ant-connect-ts/src/services/TableService.ts:92`

```typescript
queryTables: <T extends object>(query: any) => Promise<TableRecords<T>>
```

**HTTP Call:**
```typescript
queryTables: query => client.post(`/tables/query`, query)
```

## Query Structure

The query parameter is an object with the following structure:

```typescript
{
  tables: Array<{
    name?: string,           // Table name (e.g., 'CAG_STAKEHOLDERS')
    id?: string,            // Table ID (alternative to name)
    project: string,        // Project ID
    as: string,             // Alias for the response key
    columns: Array<string | { name: string, conditions?: Condition[] }>,
    returnDocBase64?: boolean,
    timestamps?: boolean,
    sbscode?: string,       // Optional SBS code filter
    sortBy?: string,
    sortByOrder?: 'asc' | 'desc'
  }>,
  offset?: number,          // Pagination offset
  limit?: number,           // Pagination limit
  projectId?: string        // Alternative project specification
}
```

## Usage Patterns

### Pattern 1: Simple Column Selection with Wildcard

**Example:** `apps/stakeholders-swot-app/src/composables/useStakeholders.ts`

```typescript
const tablesQuery = computed(() => ({
  tables: [
    {
      name: 'CAG_STAKEHOLDERS',
      project: projectId.value,
      as: 'stakeholders',
      columns: ['*'],
      returnDocBase64: true,
    },
  ],
}))
```

**Features:**
- Uses `columns: ['*']` to select all columns
- Includes `returnDocBase64: true` for document fields
- Simple, no filtering

---

### Pattern 2: Specific Columns with Conditions

**Example:** `apps/stakeholders-swot-app/src/composables/useSwotItems.ts`

```typescript
const swotTablesQuery = computed(() => ({
  tables: [
    {
      name: 'CAT_SWOT_ITEMS',
      project: projectId.value,
      as: 'swotItems',
      columns: [
        {
          name: 'resource_id',
          conditions: [
            {
              operator: '=',
              value: selectedStakeholder.value?.id,
            },
          ],
        },
        { name: 'friendly_id' },
        { name: 'title' },
        { name: 'swot_type' },
        { name: 'weight' },
      ],
    },
  ],
}))
```

**Features:**
- Specific column selection with object notation
- First column includes conditions for filtering
- Other columns use simple `{ name: 'column_name' }` format

---

### Pattern 3: Multiple Tables in Single Query

**Example:** `apps/bim-model-viewer/src/components/ModelTree.vue:41-77`

```typescript
const tableQueryPayload = computed(() => ({
  tables: [
    {
      name: APS_CLIENTS_TABLE,
      project: props.projectId ?? '',
      as: 'clients',
      columns: [
        'client_id',
        'client_secret',
        'client_region',
        'name',
        'default',
      ].map(field => ({ name: field })),
    },
    {
      name: APS_BUCKETS_TABLE,
      project: props.projectId ?? '',
      as: 'buckets',
      columns: ['key', 'policy', 'default', 'aps_client_id'].map(field => ({ name: field })),
    },
    {
      name: APS_MODELS_TABLE,
      project: props.projectId ?? '',
      as: 'models',
      columns: [
        'aps_bucket_id',
        'aps_client_id',
        'urn',
        'name',
        'default',
        'location',
        'sbs_property_location',
      ].map(field => ({ name: field })),
    },
  ],
}))
```

**Features:**
- Multiple tables queried at once (clients, buckets, models)
- Uses `.map(field => ({ name: field }))` pattern for column arrays
- Each table has unique `as` alias for response access

---

### Pattern 4: Using Table ID with Pagination

**Example:** `packages/ant-apps/ant-package-tables-viewer/src/stores/records.ts:73-98`

```typescript
function getQueryPayload() {
  const tableStore = useTableStore()

  // Resolve sbscode from client context
  const sbscode = clientStore.selectedSbs.value?.code

  const tableQuery = {
    id: tableStore.table.value?.id,  // Using table ID instead of name
    ...queryStore.queryState.value,
    ...(sbscode ? { sbscode } : {}),
  }

  let paginationQuery: Record<string, any> = {}
  if (recordsPerPage.value && recordsPerPage.value > 0) {
    paginationQuery = {
      offset: (currentPage.value - 1) * recordsPerPage.value,
      limit: recordsPerPage.value,
    }
  }

  return {
    ...paginationQuery,
    tables: [tableQuery],
  }
}
```

**Features:**
- Uses `id` instead of `name` to identify table
- Includes pagination with `offset` and `limit`
- Conditionally includes `sbscode` for filtering
- Spreads `queryState` which may include columns, sorting, etc.

---

### Pattern 5: Wrapper Function for Multiple Table Queries

**Example:** `apps/program-management/src/stores/records.ts:73-104`

```typescript
async function queryTables(tablesConfiguration: any[]) {
  if (!project.value) {
    return
  }

  const response = await queryTableApi.execute({
    tables: tablesConfiguration.map((table) => {
      return {
        name: table.name,
        columns: table.columns ?? ['*'],
        project: project.value?.id,
        returnDocBase64: true,
        timestamps: true,
      }
    }),
  })

  if (!response) {
    return
  }

  tablesConfiguration.forEach((tableConfig) => {
    const tableResponse = response[tableConfig.name]
    if (!tableResponse) {
      return
    }
    if (typeof tableConfig.onSuccess === 'function') {
      tableConfig.onSuccess(tableResponse.records)
    }
    tables.value.push({
      id: tableResponse.id,
      name: tableConfig.name,
    })
  })

  return response
}
```

**Usage:**
```typescript
await recordsStore.queryTables([
  {
    name: TABLES.PROJECTS,
    columns: projectsStore.projectColumns,
    onSuccess: projectsStore.setProjects,
  },
])
```

**Features:**
- Wrapper function that accepts configuration array
- Maps configuration to query format
- Automatically adds `returnDocBase64: true` and `timestamps: true`
- Supports callback functions via `onSuccess`

---

### Pattern 6: Simple Query with 'as' Alias

**Example:** `apps/dashboard-builder/src/composables/useRecords.ts:18-29`

```typescript
const queryPayload = (tableId: string) => {
  return {
    projectId: projectId.value,
    tables: [
      {
        id: tableId,
        as: 'records',
        columns: ['*'],
      },
    ],
  }
}
```

**Features:**
- Uses `id` instead of `name`
- Uses `projectId` at root level instead of within table object
- Simple wildcard column selection

---

### Pattern 7: Complex Query with useForgeViewer

**Example:** `packages/ant-component-library/lib/ForgeViewer/useForgeViewer.ts:149-168`

```typescript
function createTableQueryPayload(project: string) {
  return {
    tables: [
      {
        name: 'CFFA_FORGE_MODELS',
        project,
        as: 'models',
        columns: ['urn', 'name', 'enabled', 'sbscode', 'sbs_parameter', 'version'].map(field => ({
          name: field,
        })),
      },
      {
        name: 'CFFA_FORGE_CLIENT',
        project,
        as: 'client',
        columns: ['client_id', 'secret'].map(field => ({ name: field })),
      },
    ],
  }
}

// Usage:
const loadViewer = async (projectId: string, sbsCode?: string) => {
  isLoadingViewer.value = true
  return Promise.resolve(projectId)
    .then(createTableQueryPayload)
    .then(q => connect.tables.queryTables<AntModel>(q))
    .then(({ client: { records: [client] }, models: { records: models } }) => {
      // Process results
    })
}
```

**Features:**
- Separates query construction into helper function
- Uses promise chaining for cleaner async flow
- Destructures response using aliases (`client`, `models`)
- Maps column arrays to object format

---

## Response Structure

The response is keyed by the `as` alias (or `name` if no alias):

```typescript
{
  [alias]: {
    id: string,              // Table ID
    stats: {
      count: number,
      limit: number,
      offset: number
    },
    metadata: {
      count: number,
      limit: number,
      offset: number
    },
    permissions: {
      'tables.read': boolean,
      'tables.create': boolean,
      'tables.update': boolean,
      'tables.delete': boolean,
      'apps.configure': boolean
    },
    records: Array<T & { id: string }>
  }
}
```

## Common Patterns Summary

1. **Column Selection:**
   - Wildcard: `columns: ['*']`
   - String array mapped: `columns: ['col1', 'col2'].map(field => ({ name: field }))`
   - Object array: `columns: [{ name: 'col1' }, { name: 'col2' }]`
   - With conditions: `columns: [{ name: 'col1', conditions: [...] }]`

2. **Table Identification:**
   - By name: `name: 'TABLE_NAME'`
   - By ID: `id: 'table-uuid'`

3. **Project Specification:**
   - In table object: `{ name: '...', project: 'project-id', ... }`
   - At root level: `{ projectId: 'project-id', tables: [...] }`

4. **Common Options:**
   - `returnDocBase64: true` - Returns document fields as base64
   - `timestamps: true` - Includes timestamp fields
   - `sbscode: string` - Filters by SBS code
   - `as: string` - Response key alias

5. **Pagination:**
   - `offset: number` - Starting record index
   - `limit: number` - Maximum records to return

6. **API Integration:**
   - Usually wrapped with `useApi()` composable
   - Often computed based on reactive state
   - Commonly includes error handling and loading states

## How to Query a Single Record with Multiple Conditions

To query one record from a table where **column A** has a specific value AND **column B** has a specific value, you need to add conditions to multiple columns and limit the results:

```typescript
const query = {
  limit: 1,  // Limit to one record
  tables: [
    {
      name: 'YOUR_TABLE_NAME',
      project: projectId,
      as: 'result',
      columns: [
        {
          name: 'columnA',
          conditions: [
            {
              operator: '=',
              value: 'valueForA',
            },
          ],
        },
        {
          name: 'columnB',
          conditions: [
            {
              operator: '=',
              value: 'valueForB',
            },
          ],
        },
        { name: 'otherColumn1' },
        { name: 'otherColumn2' },
        // ... or use ['*'] to get all columns
      ],
    },
  ],
}

// Execute the query
const response = await connect.tables.queryTables(query)
const record = response?.result?.records[0] // Get the first (and only) record
```

### Key Points:

1. **Multiple Conditions:** Add a `conditions` array to each column you want to filter by
2. **Limit Results:** Use `limit: 1` at the root level to get only one record
3. **All Columns:** You can still include other columns without conditions to retrieve their values
4. **Access Result:** The result will be in `response[alias].records[0]`

### Supported Operators:

Based on the codebase patterns, common operators include:
- `'='` - Equals
- `'!='` - Not equals
- `'>'` - Greater than
- `'>='` - Greater than or equal
- `'<'` - Less than
- `'<='` - Less than or equal
- `'LIKE'` - Pattern matching
- `'IN'` - Value in list

### Complete Example:

```typescript
// Find a user where email = 'john@example.com' AND status = 'active'
const getUserQuery = {
  limit: 1,
  tables: [
    {
      name: 'USERS_TABLE',
      project: currentProjectId,
      as: 'user',
      columns: [
        {
          name: 'email',
          conditions: [
            {
              operator: '=',
              value: 'john@example.com',
            },
          ],
        },
        {
          name: 'status',
          conditions: [
            {
              operator: '=',
              value: 'active',
            },
          ],
        },
        { name: 'id' },
        { name: 'name' },
        { name: 'role' },
      ],
    },
  ],
}

const response = await connect.tables.queryTables(getUserQuery)
const user = response?.user?.records[0]

if (user) {
  console.log('Found user:', user.name)
} else {
  console.log('No matching user found')
}
```

---

## Files Analyzed

- `packages/ant-connect-ts/src/services/TableService.ts`
- `packages/ant-apps/ant-package-tables-viewer/src/stores/records.ts`
- `packages/ant-component-library/lib/ForgeViewer/useForgeViewer.ts`
