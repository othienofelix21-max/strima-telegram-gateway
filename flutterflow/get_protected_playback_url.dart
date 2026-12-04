// Add below FlutterFlow's generated imports as a String-returning custom action.
// Parameters: mediaId (String), mediaType (String: movie or episode).
// This draft requires the strima-playback function to be configured first.

Future<String> getProtectedPlaybackUrl(
  String mediaId,
  String mediaType,
) async {
  final id = mediaId.trim();
  final type = mediaType.trim().toLowerCase();
  if (id.isEmpty || (type != 'movie' && type != 'episode')) {
    throw Exception('This video is unavailable.');
  }

  final client = SupaFlow.client;
  final session = client.auth.currentSession;
  if (session == null) {
    throw Exception('Please sign in to watch this video.');
  }

  final response = await client.functions.invoke(
    'strima-playback',
    body: {'id': id, 'type': type},
    headers: {'Authorization': 'Bearer ${session.accessToken}'},
  );
  final data = response.data;
  final value = data is Map ? data['url'] : null;
  final url = value is String ? Uri.tryParse(value) : null;
  if (url == null || url.scheme != 'https' || url.host.isEmpty) {
    throw Exception('Unable to open this video. Please try again.');
  }
  return url.toString();
}
