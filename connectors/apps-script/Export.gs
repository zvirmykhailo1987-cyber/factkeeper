// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Mykhailo Zvir
//
// Sample for Google Apps Script: export a Drive folder of Docs and Sheets (and labelled mail) as files factkeeper can read.
// NOT RUN AGAINST A LIVE GOOGLE WORKSPACE. Only its syntax is checked (node --check). Try it on a test folder first.
//
// It reads the folder named below and writes into an export folder of the same account. It sends nothing anywhere.
// Set the two folder ids, run exportAll() once by hand, and only then add a daily trigger yourself.

var SOURCE_FOLDER_ID = 'PASTE_THE_ID_OF_THE_KNOWLEDGE_BASE_FOLDER';
var EXPORT_FOLDER_ID = 'PASTE_THE_ID_OF_AN_EMPTY_EXPORT_FOLDER';
var MAIL_LABEL = ''; // e.g. 'factkeeper' to export labelled mail; empty exports no mail
var MAX_FILES = 500;

function exportAll() {
  var state = { written: 0, skipped: [] };
  var out = DriveApp.getFolderById(EXPORT_FOLDER_ID);
  walk_(DriveApp.getFolderById(SOURCE_FOLDER_ID), child_(out, 'pages'), state);
  if (MAIL_LABEL) {
    mail_(child_(out, 'mail'), state);
  }
  console.log(state.written + ' files written, ' + state.skipped.length + ' skipped: ' + state.skipped.join('; '));
}

function walk_(folder, target, state) {
  var files = folder.getFiles();
  while (files.hasNext() && state.written < MAX_FILES) {
    var f = files.next();
    var type = f.getMimeType();
    if (type === MimeType.GOOGLE_DOCS) {
      put_(target, safe_(f.getName()) + '.html', fetch_('https://docs.google.com/feeds/download/documents/export/Export?id=' + f.getId() + '&exportFormat=html'), state);
    } else if (type === MimeType.GOOGLE_SHEETS) {
      sheets_(f, target, state);
    } else if (type === 'text/markdown' || type === 'text/csv' || type === 'text/plain') {
      put_(target, safe_(f.getName()), f.getBlob().getDataAsString(), state);
    } else {
      state.skipped.push(f.getName() + ' (' + type + ')');
    }
  }
  var folders = folder.getFolders();
  while (folders.hasNext()) {
    var sub = folders.next();
    walk_(sub, child_(target, safe_(sub.getName())), state);
  }
}

// One CSV per visible sheet, quoted the way factkeeper reads it.
function sheets_(file, target, state) {
  var book = SpreadsheetApp.openById(file.getId());
  book.getSheets().forEach(function (sheet) {
    if (sheet.isSheetHidden() || sheet.getLastRow() === 0) {
      return;
    }
    var rows = sheet.getDataRange().getDisplayValues().map(function (row) {
      return row.map(cell_).join(',');
    });
    put_(target, safe_(file.getName() + '-' + sheet.getName()) + '.csv', rows.join('\n') + '\n', state);
  });
}

function cell_(value) {
  var text = String(value);
  return /[",\n\r]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
}

function mail_(target, state) {
  GmailApp.search('label:' + MAIL_LABEL, 0, 100).forEach(function (thread) {
    thread.getMessages().forEach(function (message) {
      var day = Utilities.formatDate(message.getDate(), 'UTC', 'yyyy-MM-dd');
      put_(target, day + '-' + message.getId() + '.eml', message.getRawContent(), state);
    });
  });
}

// The export link is read with this script's own token; the account running it must be able to read the file.
function fetch_(url) {
  return UrlFetchApp.fetch(url, { headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() } }).getContentText('UTF-8');
}

function put_(folder, name, text, state) {
  var old = folder.getFilesByName(name);
  if (old.hasNext()) {
    var file = old.next();
    if (file.getBlob().getDataAsString() !== text) {
      file.setContent(text);
      state.written += 1;
    }
    return;
  }
  folder.createFile(name, text, MimeType.PLAIN_TEXT);
  state.written += 1;
}

function child_(folder, name) {
  var found = folder.getFoldersByName(name);
  return found.hasNext() ? found.next() : folder.createFolder(name);
}

function safe_(name) {
  return name.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 80) || 'untitled';
}
