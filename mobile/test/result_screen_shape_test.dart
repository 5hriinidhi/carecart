// The result screen renders the POST /scan/verdict shape ONLY — a live verdict
// or the Phase 2 fixture adapted by demoVerdict(). The tier label always comes
// from chipFor(score) (Phase 2.1), never a hand-set field.

import 'package:carecart/src/core/product_api.dart';
import 'package:carecart/src/core/severity.dart';
import 'package:carecart/src/core/theme.dart';
import 'package:carecart/src/features/result/result_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

Widget _host(Widget child) =>
    MaterialApp(theme: buildCareCartTheme(), home: Scaffold(body: child));

ScanVerdict _verdict(int score) => ScanVerdict(
      score: score,
      tier: 'ignored', // the screen derives the label from chipFor(score)
      hardStop: false,
      reasons: const [
        VerdictReason(
            kind: 'condition_ceiling',
            severity: 'moderate',
            points: 12,
            title: 'High sodium for Hypertension'),
      ],
    );

void main() {
  group('demoVerdict adapts the fixture into the real shape', () {
    test('score + tier come straight from the fixture score via chipFor', () {
      final v = demoVerdict('noodles');
      expect(v.score, 24);
      expect(v.tier, chipFor(24).tone.name); // 'avoid'
      expect(v.tier, 'avoid');
      expect(v.reasons, isNotEmpty);
      expect(v.reasons.first.title, 'Maltodextrin'); // fixture flag -> reason
    });

    test('a safe fixture maps through chipFor to a safe tier', () {
      final v = demoVerdict('chana');
      expect(v.score, 86);
      expect(v.tier, 'safe');
    });

    test('unknown id falls back, never throws', () {
      expect(() => demoVerdict('does-not-exist'), returnsNormally);
    });
  });

  group('chipFor renders the live score correctly on the screen', () {
    testWidgets('a live avoid verdict shows the score + "Avoid"', (tester) async {
      await tester.pumpWidget(_host(ResultScreen(verdict: _verdict(24))));
      expect(tester.widget<Text>(find.byKey(const Key('verdict-score'))).data, '24');
      expect(tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Avoid');
    });

    testWidgets('boundary: score 70 -> "Safe for you", 69 -> "Caution"',
        (tester) async {
      await tester.pumpWidget(_host(ResultScreen(verdict: _verdict(70))));
      expect(tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data,
          'Safe for you');

      await tester.pumpWidget(_host(ResultScreen(verdict: _verdict(69))));
      expect(
          tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Caution');

      await tester.pumpWidget(_host(ResultScreen(verdict: _verdict(45))));
      expect(
          tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Caution');

      await tester.pumpWidget(_host(ResultScreen(verdict: _verdict(44))));
      expect(
          tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Avoid');
    });

    testWidgets('the demo picker path renders through the same widget', (tester) async {
      await tester.pumpWidget(_host(const ResultScreen(productId: 'noodles')));
      expect(tester.widget<Text>(find.byKey(const Key('verdict-score'))).data, '24');
      expect(tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Avoid');
      expect(find.text('Why this verdict'), findsOneWidget);
      // the retired fixture sections are gone
      expect(find.text('Per serving, against your ceilings'), findsNothing);
      expect(find.text('Safer swaps, same shelf'), findsNothing);
    });

    testWidgets('lifestyle multipliers are shown, and only when present',
        (tester) async {
      const plain = ScanVerdict(
        score: 60, tier: 'ignored', hardStop: false,
        reasons: [VerdictReason(kind: 'poor_fit', severity: 'low', points: 6,
            title: 'High added sugar')],
      );
      await tester.pumpWidget(_host(const ResultScreen(verdict: plain)));
      expect(find.byKey(const Key('verdict-lifestyle-applied')), findsNothing);

      const adjusted = ScanVerdict(
        score: 58, tier: 'ignored', hardStop: false,
        reasons: [VerdictReason(kind: 'poor_fit', severity: 'low', points: 8,
            title: 'High added sugar')],
        lifestyleApplied: ['stress 22/100 ×1.25 on added_sugar'],
      );
      await tester.pumpWidget(_host(const ResultScreen(verdict: adjusted)));
      expect(find.byKey(const Key('verdict-lifestyle-applied')), findsOneWidget);
      expect(find.textContaining('high stress raised the added sugar penalty'),
          findsOneWidget);
    });

    testWidgets('hard_stop verdict shows the allergen badge', (tester) async {
      final v = ScanVerdict(
        score: 0,
        tier: 'avoid',
        hardStop: true,
        reasons: const [
          VerdictReason(
              kind: 'allergen', severity: 'high', points: 0, title: 'Contains peanut'),
        ],
      );
      await tester.pumpWidget(_host(ResultScreen(verdict: v)));
      expect(find.byKey(const Key('verdict-hardstop-badge')), findsOneWidget);
      expect(tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Avoid');
    });

    testWidgets('diet_stop verdict shows the diet-conflict badge, not the allergen one',
        (tester) async {
      final v = ScanVerdict(
        score: 0,
        tier: 'avoid',
        hardStop: false,
        dietStop: true,
        reasons: const [
          VerdictReason(
              kind: 'diet_exclusion',
              severity: 'high',
              points: 0,
              title: 'Contains meat — conflicts with your "Vegetarian" preference'),
        ],
      );
      await tester.pumpWidget(_host(ResultScreen(verdict: v)));
      expect(find.byKey(const Key('verdict-dietstop-badge')), findsOneWidget);
      expect(find.byKey(const Key('verdict-hardstop-badge')), findsNothing);
      expect(tester.widget<Text>(find.byKey(const Key('verdict-tier'))).data, 'Avoid');
    });

    testWidgets('medications checked shows points, not just the drug class',
        (tester) async {
      const v = ScanVerdict(
        score: 65,
        tier: 'ignored',
        hardStop: false,
        reasons: [
          VerdictReason(
              kind: 'drug_interaction',
              severity: 'high',
              points: 35,
              title: 'Warfarin (anticoagulant) interacts with vitamin K'),
        ],
        medications: [
          MedMatch(
              name: 'Warfarin', drugClasses: ['anticoagulant'], identified: true, points: 35),
          MedMatch(
              name: 'Ramipril', drugClasses: ['ACE inhibitor'], identified: true, points: 0),
          MedMatch(name: 'Zibblewockzine', identified: false),
        ],
      );
      await tester.pumpWidget(_host(const ResultScreen(verdict: v)));
      expect(find.textContaining('Warfarin (anticoagulant) — flagged, −35 pts'),
          findsOneWidget);
      expect(
          find.textContaining('Ramipril (ACE inhibitor) — no concerns found for this product'),
          findsOneWidget);
      expect(
          find.textContaining('Zibblewockzine — not identified, not checked for interactions'),
          findsOneWidget);
    });
  });
}
