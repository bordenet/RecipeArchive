import 'dart:convert';

import 'package:flutter_dotenv/flutter_dotenv.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:recipe_archive/services/diagnostic_service.dart';

void main() {
  setUpAll(() {
    dotenv.loadFromString(
      envString: 'API_BASE_URL=https://example.invalid/dev',
    );
  });

  test('diagnostic summary sends the caller authorization token', () async {
    final client = MockClient((request) async {
      expect(request.url.path, '/dev/v1/diagnostic-summary');
      expect(request.headers['authorization'], 'Bearer synthetic-token');
      return http.Response(
        jsonEncode({
          'totalFailures': 2,
          'failuresByDomain': {'example.invalid': 2},
          'failuresByType': {'parser': 2},
          'commonPatterns': [],
          'recentFailures': [],
          'parserSuggestions': [],
          'lastAnalyzed': '2026-12-18T00:00:00Z',
        }),
        200,
      );
    });
    final summary = await http.runWithClient(
      () => DiagnosticService().getDiagnosticSummary(
        authToken: 'synthetic-token',
      ),
      () => client,
    );
    expect(summary?.totalFailures, 2);
  });

  test('diagnostic summary refuses blank credentials and respects forbidden responses', () async {
    var requests = 0;
    final client = MockClient((request) async {
      requests++;
      return http.Response('{}', 403);
    });
    await http.runWithClient(() async {
      expect(
        await DiagnosticService().getDiagnosticSummary(authToken: ''),
        isNull,
      );
      expect(requests, 0);
      expect(
        await DiagnosticService().getDiagnosticSummary(
          authToken: 'denied-token',
        ),
        isNull,
      );
      expect(requests, 1);
    }, () => client);
  });
}
