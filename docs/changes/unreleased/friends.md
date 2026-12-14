### Added

- Open Friends with Ctrl+6 to add other Wisc players, manage requests, and chat one-on-one with accepted friends. A badge shows new messages and incoming requests.
- Search your friends, filter by availability, and choose Online, Away, or Invisible. Blocking or removing a friend clears the conversation for both of you.
- Filter unread chats, copy usernames, and spot unsent drafts. Press Ctrl+F in a chat to search loaded messages or jump back to the latest message with one click.

### Changed

- Friends now shares the Skins sign-in card and shows player heads from public Wisc skins. Incoming and sent requests appear in separate groups.
- Chat groups consecutive messages under one timestamp. Messages appear immediately while sending, with Retry and Discard for failed deliveries.
- Friends shows a live typing indicator that respects Invisible mode. Private updates, batched sends, and slower fallback checks reduce background traffic.
- Improved Friends and Wisc API connection reliability with keep-alive HTTP connection pooling, persistent disk caching for friend heads, and exponential backoff on reconnects.
