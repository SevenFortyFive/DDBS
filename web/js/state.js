/**
 * Mutable state for the single-page UI.
 *
 * Kept in one object so page modules can read the current filter, page
 * cursor, and search configuration without passing them through every call.
 */

export const state = {
  isAdmin: false,
  page: '',
  pageIndex: 0,
  cursors: [''],
  next: '',
  filters: {},
  library: null,
  total: 0,
  photoCases: null,
  query: null,
  preview: null,
  queryMode: 'image',
  listRequest: 0,
};
