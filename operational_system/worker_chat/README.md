# CityVoice worker chat

- Private rooms are scoped to a shared active team and two workers. Team rooms are scoped to the worker's active membership. The coordination room is available to workers with an active team membership across services.
- Every page, message, image and read endpoint checks the current user's role and membership on the server. Only messages from the relevant membership start time are visible. Images are resized and stored in a private database column, not public MEDIA_ROOT. Direct chats show peer read receipts. Group chats show unread counts for the current worker.
- The browser updates the list and selected thread approximately every 3.5 seconds while visible. This is polling, not WebSockets or push notifications. The feature does not send anything to WhatsApp. Text and JPEG/PNG/WebP uploads up to 4 MB are supported. Arbitrary files and formal links to orders are not included in this release; an order reference can be sent as text.
- No chat content is included in the analytical ETL. Access is not end-to-end encrypted; server/database administrators can access stored data. Use HTTPS and established backup/access controls in deployment.
