import 'package:flutter/foundation.dart'
    show TargetPlatform, defaultTargetPlatform, kIsWeb;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:google_sign_in/google_sign_in.dart';

import 'api_client.dart' show googleServerClientId;

/// Outcome of asking Google for an ID token on this device.
sealed class GoogleSignInOutcome {
  const GoogleSignInOutcome();
}

/// Got a token — hand it to `POST /auth/google`.
class GoogleIdToken extends GoogleSignInOutcome {
  const GoogleIdToken(this.idToken);
  final String idToken;
}

/// The user backed out of the Google account picker. Not an error — show nothing.
class GoogleSignInCancelled extends GoogleSignInOutcome {
  const GoogleSignInCancelled();
}

/// Something went wrong (no Play services, misconfigured client, no token in the
/// response, …). [message] is safe to show inline.
class GoogleSignInFailed extends GoogleSignInOutcome {
  const GoogleSignInFailed(this.message);
  final String message;
}

/// Wraps `google_sign_in` so the onboarding flow depends on a small seam it can
/// fake in tests. Android-only for now — [isSupported] is false elsewhere and
/// [getIdToken] returns [GoogleSignInFailed].
class GoogleSignInService {
  GoogleSignInService({GoogleSignIn? client})
      : _google = client ??
            GoogleSignIn(
              serverClientId: googleServerClientId,
              scopes: const ['email'],
            );

  final GoogleSignIn _google;

  bool get isSupported =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  Future<GoogleSignInOutcome> getIdToken() async {
    if (!isSupported) {
      return const GoogleSignInFailed(
        'Google sign-in is available on Android for now — use your phone number.',
      );
    }
    try {
      final account = await _google.signIn();
      if (account == null) return const GoogleSignInCancelled();
      final auth = await account.authentication;
      final token = auth.idToken;
      if (token == null || token.isEmpty) {
        return const GoogleSignInFailed(
          "Google didn't return a sign-in token. Please try again.",
        );
      }
      return GoogleIdToken(token);
    } catch (_) {
      // Deliberately no interpolation of the error — it can carry account detail.
      return const GoogleSignInFailed(
        "Couldn't finish signing in with Google. Please try again.",
      );
    }
  }
}

final googleSignInServiceProvider =
    Provider<GoogleSignInService>((ref) => GoogleSignInService());
