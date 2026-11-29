import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../core/api.dart';
import '../core/theme.dart';
import '../features/auth/presentation/auth_provider.dart';
import '../screens/auth_screen.dart';
import '../screens/dashboard_screen.dart';
import '../screens/detail_screens.dart';
import '../screens/more_screen.dart' show AlertsScreen;
import '../screens/products_screen.dart';
import '../screens/product_detail_screen.dart';
import '../screens/product_editor_screen.dart';
import '../screens/receipt_screen.dart';
import '../screens/legal_screen.dart';
import '../screens/market_insights_screen.dart';
import '../screens/notification_preferences_screen.dart';
import '../screens/sell_screen.dart';
import '../screens/stock_screen.dart';
import 'shell.dart';

final routerProvider = Provider<GoRouter>((ref) {
  final refresh = _RouterRefresh();
  ref.listen(sessionProvider, (_, _) => refresh.ping());
  final router = GoRouter(
    initialLocation: '/splash',
    refreshListenable: refresh,
    errorBuilder: (context, _) => Scaffold(
      body: Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.link_off_outlined, size: 48),
              const SizedBox(height: 12),
              Text(
                'That page isn’t available',
                style: Theme.of(context).textTheme.titleLarge,
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 6),
              const Text(
                'The link may be incorrect or the page may have moved.',
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 16),
              FilledButton(
                onPressed: () => context.go('/dashboard'),
                child: const Text('Go to home'),
              ),
            ],
          ),
        ),
      ),
    ),
    redirect: (context, state) {
      final session = ref.read(sessionProvider);
      final path = state.matchedLocation;
      const authRoutes = {'/login', '/register', '/forgot-password'};
      if (session.status == SessionStatus.loading) {
        return path == '/splash' ? null : '/splash';
      }
      if (!session.onboardingComplete && path != '/onboarding') {
        return '/onboarding';
      }
      if (!session.onboardingComplete && path == '/onboarding') return null;
      if (session.status == SessionStatus.signedOut) {
        return authRoutes.contains(path) ? null : '/login';
      }
      if (path == '/onboarding' ||
          path == '/splash' ||
          path == '/login' ||
          path == '/register' ||
          path == '/forgot-password') {
        return '/dashboard';
      }
      return null;
    },
    routes: [
      GoRoute(path: '/splash', builder: (_, _) => const SplashPage()),
      GoRoute(path: '/onboarding', builder: (_, _) => const OnboardingPage()),
      GoRoute(
        path: '/login',
        builder: (context, _) => AuthScreen(
          onAuthenticated: () => ref.read(sessionProvider.notifier).signedIn(),
          onForgotPassword: () => context.go('/forgot-password'),
        ),
      ),
      GoRoute(
        path: '/register',
        builder: (_, _) => AuthScreen(
          startInRegistration: true,
          onAuthenticated: () => ref.read(sessionProvider.notifier).signedIn(),
        ),
      ),
      GoRoute(
        path: '/forgot-password',
        builder: (_, _) => const ForgotPasswordPage(),
      ),
      ShellRoute(
        builder: (context, state, child) =>
            StockPesaShell(location: state.matchedLocation, child: child),
        routes: [
          GoRoute(
            path: '/dashboard',
            builder: (_, _) => const DashboardScreen(),
          ),
          GoRoute(
            path: '/products',
            builder: (_, _) => const ProductsScreen(),
            routes: [
              GoRoute(
                path: 'add',
                builder: (_, state) => ProductsScreen(
                  initialAction: 'add',
                  initialBarcode: state.uri.queryParameters['barcode'],
                ),
              ),
              GoRoute(
                path: 'import',
                builder: (_, _) =>
                    const ProductsScreen(initialAction: 'import'),
              ),
              GoRoute(
                path: ':productId',
                builder: (_, state) => ProductDetailScreen(
                  productId: state.pathParameters['productId']!,
                ),
              ),
              GoRoute(
                path: ':productId/edit',
                builder: (_, state) => ProductEditorScreen(
                  productId: state.pathParameters['productId']!,
                ),
              ),
            ],
          ),
          GoRoute(
            path: '/sell',
            builder: (_, state) => SellScreen(
              initialCustomerId: state.uri.queryParameters['customerId'],
              initialProductId: state.uri.queryParameters['productId'],
              initialScan: state.uri.queryParameters['scan'] == 'true',
            ),
            routes: [
              GoRoute(path: 'cart', builder: (_, _) => const SellScreen()),
              GoRoute(
                path: 'payment',
                builder: (_, _) => const SellScreen(paymentStep: true),
              ),
              GoRoute(
                path: 'success/:saleId',
                builder: (context, state) => SaleSuccessPage(
                  saleId: state.pathParameters['saleId']!,
                  checkout: state.extra is Map
                      ? Map<String, dynamic>.from(state.extra as Map)
                      : null,
                ),
              ),
            ],
          ),
          GoRoute(
            path: '/stock',
            builder: (_, _) => const StockScreen(),
            routes: [
              GoRoute(
                path: 'intake',
                builder: (_, _) => const StockScreen(initialAction: 'intake'),
              ),
              GoRoute(
                path: 'adjust',
                builder: (_, _) => const StockScreen(initialAction: 'adjust'),
              ),
              GoRoute(
                path: 'count',
                builder: (_, _) => const StockCountsScreen(),
              ),
              GoRoute(
                path: 'movements',
                builder: (_, _) =>
                    const StockScreen(initialAction: 'movements'),
              ),
            ],
          ),
          GoRoute(
            path: '/customers',
            builder: (_, _) => const CustomersScreen(),
            routes: [
              GoRoute(
                path: ':customerId',
                builder: (_, state) => CustomerDetailScreen(
                  customerId: state.pathParameters['customerId']!,
                ),
              ),
            ],
          ),
          GoRoute(path: '/alerts', builder: (_, _) => const AlertsScreen()),
          GoRoute(
            path: '/sales',
            builder: (_, _) => const SalesHistoryScreen(),
          ),
          GoRoute(
            path: '/sales/:saleId/receipt',
            builder: (_, state) =>
                ReceiptPreviewScreen(saleId: state.pathParameters['saleId']!),
          ),
          GoRoute(
            path: '/categories',
            builder: (_, _) => const CategoriesScreen(),
          ),
          GoRoute(path: '/reports', builder: (_, _) => const ReportsScreen()),
          GoRoute(
            path: '/market-insights',
            builder: (_, _) => const MarketInsightsScreen(),
          ),
          GoRoute(
            path: '/notification-settings',
            builder: (_, _) => const NotificationPreferencesScreen(),
          ),
          GoRoute(
            path: '/settings',
            builder: (_, _) => const BusinessSettingsScreen(),
          ),
          GoRoute(
            path: '/privacy',
            builder: (_, _) => const LegalScreen(privacy: true),
          ),
          GoRoute(
            path: '/terms',
            builder: (_, _) => const LegalScreen(privacy: false),
          ),
          GoRoute(path: '/staff', builder: (_, _) => const StaffScreen()),
          GoRoute(path: '/more', builder: (_, _) => const MoreHubScreen()),
        ],
      ),
    ],
  );
  ref.onDispose(() {
    router.dispose();
    refresh.dispose();
  });
  return router;
});

class _RouterRefresh extends ChangeNotifier {
  void ping() => notifyListeners();
}

class SplashPage extends StatelessWidget {
  const SplashPage({super.key});
  @override
  Widget build(BuildContext context) => const Scaffold(
    body: Center(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Image(
            image: AssetImage('assets/branding/logo-wordmark-1440.png'),
            width: 240,
            height: 55,
            fit: BoxFit.contain,
            semanticLabel: 'StockPesa',
          ),
          SizedBox(height: 24),
          CircularProgressIndicator(),
        ],
      ),
    ),
  );
}

class OnboardingPage extends ConsumerStatefulWidget {
  const OnboardingPage({super.key});
  @override
  ConsumerState<OnboardingPage> createState() => _OnboardingPageState();
}

class _OnboardingPageState extends ConsumerState<OnboardingPage> {
  final controller = PageController();
  int page = 0;
  static const slides = [
    (
      Icons.inventory_2_outlined,
      'Know your stock',
      'See what is on hand and catch low stock before it slows your shop.',
    ),
    (
      Icons.point_of_sale_outlined,
      'Sell with confidence',
      'Record cash, M-Pesa, bank, card, and credit sales in one place.',
    ),
    (
      Icons.insights_outlined,
      'Grow with clear numbers',
      'Use live business reports to make better day-to-day decisions.',
    ),
  ];
  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  Future<void> finish() async {
    await ref.read(sessionProvider.notifier).finishOnboarding();
    if (mounted) {
      context.go('/login');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            children: [
              Align(
                alignment: Alignment.centerRight,
                child: TextButton(onPressed: finish, child: const Text('Skip')),
              ),
              Expanded(
                child: PageView.builder(
                  controller: controller,
                  itemCount: slides.length,
                  onPageChanged: (v) => setState(() => page = v),
                  itemBuilder: (_, i) => Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      if (i == 0)
                        Image.asset(
                          'assets/branding/onboarding-stock.png',
                          width: 240,
                          height: 180,
                          fit: BoxFit.contain,
                          semanticLabel: 'Retail shelves and inventory box',
                        )
                      else
                        Icon(
                          slides[i].$1,
                          size: 94,
                          color: const Color(0xFF0B7A4B),
                        ),
                      const SizedBox(height: 32),
                      Text(
                        slides[i].$2,
                        style: Theme.of(context).textTheme.headlineMedium
                            ?.copyWith(fontWeight: FontWeight.w800),
                        textAlign: TextAlign.center,
                      ),
                      const SizedBox(height: 12),
                      Text(
                        slides[i].$3,
                        textAlign: TextAlign.center,
                        style: Theme.of(context).textTheme.bodyLarge,
                      ),
                    ],
                  ),
                ),
              ),
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: List.generate(
                  3,
                  (i) => Container(
                    margin: const EdgeInsets.all(4),
                    width: i == page ? 22 : 8,
                    height: 8,
                    decoration: BoxDecoration(
                      color: i == page
                          ? const Color(0xFF0B7A4B)
                          : Colors.black26,
                      borderRadius: BorderRadius.circular(8),
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 18),
              FilledButton(
                onPressed: page == 2
                    ? finish
                    : () => controller.nextPage(
                        duration: const Duration(milliseconds: 250),
                        curve: Curves.easeOut,
                      ),
                child: Text(page == 2 ? 'Get started' : 'Continue'),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class ForgotPasswordPage extends StatelessWidget {
  const ForgotPasswordPage({super.key});
  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Password help')),
    body: Padding(
      padding: const EdgeInsets.all(24),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Icon(Icons.lock_reset_outlined, size: 48),
          const SizedBox(height: 16),
          Text(
            'Password reset is not available yet',
            style: Theme.of(context).textTheme.titleLarge,
          ),
          const SizedBox(height: 8),
          const Text(
            'The current StockPesa API does not provide a password reset endpoint. Please contact your business administrator to reset access.',
          ),
          const SizedBox(height: 20),
          FilledButton(
            onPressed: () => context.go('/login'),
            child: const Text('Back to sign in'),
          ),
        ],
      ),
    ),
  );
}

class SaleSuccessPage extends StatefulWidget {
  const SaleSuccessPage({super.key, required this.saleId, this.checkout});
  final String saleId;
  final Map<String, dynamic>? checkout;
  @override
  State<SaleSuccessPage> createState() => _SaleSuccessPageState();
}

class _SaleSuccessPageState extends State<SaleSuccessPage> {
  late Future<Map<String, dynamic>> sale;
  Timer? _pollTimer;
  bool _refreshing = false, _checkingStatus = false;
  String? _pollError;
  DateTime _startedAt = DateTime.now();

  @override
  void initState() {
    super.initState();
    sale = _load();
    if (widget.checkout?['stkPush'] == true) {
      _pollTimer = Timer.periodic(
        const Duration(seconds: 4),
        (_) => _pollPaymentStatus(),
      );
    }
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    super.dispose();
  }

  Future<Map<String, dynamic>> _load() async => Map<String, dynamic>.from(
    (await dio.get('/sales/${widget.saleId}')).data as Map,
  );

  Future<void> _refreshSale({bool silent = false}) async {
    if (_refreshing || !mounted) return;
    _refreshing = true;
    try {
      final updated = await _load();
      if (!mounted) return;
      _pollError = null;
      setState(() => sale = Future.value(updated));
      final payments = updated['payments'] as List? ?? [];
      if (!payments.any(
        (payment) =>
            payment['method'] == 'MPESA' &&
            ['PENDING', 'INITIATING'].contains(payment['status']),
      )) {
        _pollTimer?.cancel();
        _pollTimer = null;
      }
    } catch (error) {
      if (!silent && mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(apiError(error))));
      }
    } finally {
      _refreshing = false;
    }
  }

  Future<void> _pollPaymentStatus() async {
    if (_checkingStatus || _refreshing || !mounted) return;
    _checkingStatus = true;
    try {
      final currentSale = await sale;
      final payment = (currentSale['payments'] as List? ?? [])
          .where((row) => row['method'] == 'MPESA')
          .firstOrNull;
      final paymentId = payment?['id']?.toString();
      if (paymentId == null ||
          !['PENDING', 'INITIATING'].contains(payment?['status'])) {
        _pollTimer?.cancel();
        _pollTimer = null;
        return;
      }
      final status = Map<String, dynamic>.from(
        (await dio.get('/payments/mpesa/$paymentId/status')).data as Map,
      );
      _pollError = null;
      if (status['status'] != payment?['status']) {
        await _refreshSale(silent: true);
      } else if (mounted) {
        setState(() {});
      }
    } catch (error) {
      _pollError = apiError(error);
      if (mounted) setState(() {});
    } finally {
      _checkingStatus = false;
    }
  }

  Future<void> _manualMpesaConfirmation(
    String paymentId,
    Map<String, dynamic> saleData,
  ) async {
    final receipt = TextEditingController();
    final amount = TextEditingController(
      text: numberValue(saleData['balanceDue']).toStringAsFixed(2),
    );
    final input = await showDialog<(String, double)>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Enter M-Pesa confirmation'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Text(
              'Check the customer’s confirmed M-Pesa message before entering the code.',
            ),
            const SizedBox(height: 10),
            TextField(
              controller: receipt,
              autofocus: true,
              textCapitalization: TextCapitalization.characters,
              inputFormatters: [
                FilteringTextInputFormatter.allow(RegExp(r'[A-Za-z0-9]')),
              ],
              decoration: const InputDecoration(
                labelText: 'M-Pesa confirmation code',
              ),
            ),
            TextField(
              controller: amount,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: const InputDecoration(
                labelText: 'Amount received (KES)',
              ),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () {
              final code = receipt.text.trim();
              final paid = double.tryParse(amount.text.trim());
              if (!RegExp(r'^[A-Za-z0-9]{6,32}$').hasMatch(code) ||
                  paid == null ||
                  !paid.isFinite ||
                  paid <= 0 ||
                  paid > numberValue(saleData['balanceDue'])) {
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(
                    content: Text('Enter a valid code and amount due.'),
                  ),
                );
                return;
              }
              Navigator.pop(context, (code, paid));
            },
            child: const Text('Confirm payment'),
          ),
        ],
      ),
    );
    receipt.dispose();
    amount.dispose();
    if (input == null || !mounted) return;
    try {
      await dio.post(
        '/payments/mpesa/$paymentId/manual-confirm',
        data: {'receiptNumber': input.$1, 'amount': input.$2},
      );
      await _refreshSale();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(apiError(error))));
      }
    }
  }

  Future<void> _retryStkPush(String paymentId) async {
    final phone = TextEditingController();
    final number = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Retry M-Pesa request'),
        content: TextField(
          controller: phone,
          autofocus: true,
          keyboardType: TextInputType.phone,
          decoration: const InputDecoration(
            labelText: 'Customer phone number',
            hintText: '07… or 2547…',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () {
              final value = phone.text.trim();
              final normalized = value.replaceAll(RegExp(r'[\s()-]'), '');
              if (!RegExp(r'^(?:\+?254|0)[17]\d{8}$').hasMatch(normalized)) {
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(
                    content: Text('Enter a valid Kenyan phone number.'),
                  ),
                );
                return;
              }
              Navigator.pop(context, value);
            },
            child: const Text('Send STK Push'),
          ),
        ],
      ),
    );
    phone.dispose();
    if (number == null || !mounted) return;
    try {
      await dio.post(
        '/payments/mpesa/$paymentId/stk-push',
        data: {'phone': number},
      );
      _startedAt = DateTime.now();
      if (_pollTimer?.isActive != true) {
        _pollTimer = Timer.periodic(
          const Duration(seconds: 4),
          (_) => _pollPaymentStatus(),
        );
      }
      await _refreshSale();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(apiError(error))));
      }
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('Sale complete')),
    body: FutureBuilder<Map<String, dynamic>>(
      future: sale,
      builder: (context, snapshot) {
        if (snapshot.hasError) {
          return Center(child: Text(apiError(snapshot.error!)));
        }
        if (!snapshot.hasData) {
          return const Center(child: CircularProgressIndicator());
        }
        final data = snapshot.data!;
        final payments = data['payments'] as List? ?? [];
        final method =
            widget.checkout?['method']?.toString() ??
            payments.firstOrNull?['method']?.toString() ??
            'CREDIT';
        final awaitingPayment = payments.any(
          (payment) =>
              payment['method'] == 'MPESA' &&
              ['PENDING', 'INITIATING'].contains(payment['status']),
        );
        final mpesaPayment = payments
            .where((payment) => payment['method'] == 'MPESA')
            .firstOrNull;
        final paymentId = mpesaPayment?['id']?.toString();
        final stkFailed = mpesaPayment?['status'] == 'FAILED';
        final change = method == 'CASH'
            ? math.max(
                0,
                numberValue(widget.checkout?['cashReceived']) -
                    numberValue(data['amountPaid']),
              )
            : 0;
        return Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 440),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    awaitingPayment
                        ? Icons.pending_outlined
                        : Icons.check_circle_outline,
                    color: awaitingPayment ? C.warn : const Color(0xFF0B7A4B),
                    size: 72,
                  ),
                  const SizedBox(height: 12),
                  Text(
                    awaitingPayment
                        ? 'Waiting for M-Pesa'
                        : stkFailed
                        ? 'Payment not confirmed'
                        : 'Sale complete',
                    style: const TextStyle(
                      fontSize: 24,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text('Receipt ${data['saleNumber'] ?? widget.saleId}'),
                  Text('Total ${kes(numberValue(data['total']))}'),
                  Text('Payment method: $method'),
                  if (method == 'CASH' && change > 0)
                    Text('Change due: ${kes(change)}'),
                  if (numberValue(data['balanceDue']) > 0)
                    Text(
                      'Balance due: ${kes(numberValue(data['balanceDue']))}',
                    ),
                  Text(
                    awaitingPayment
                        ? DateTime.now().difference(_startedAt).inSeconds >= 120
                              ? 'Still waiting. Check the customer’s phone or enter their confirmed M-Pesa code.'
                              : 'Waiting for customer approval. Ask them to enter their M-Pesa PIN.'
                        : stkFailed
                        ? 'No M-Pesa payment was confirmed. Retry the request or enter the customer’s confirmed code.'
                        : 'Payment status: ${data['status'] ?? 'completed'}',
                  ),
                  if (widget.checkout?['paymentStartError'] is String)
                    Text(widget.checkout!['paymentStartError'] as String),
                  if (awaitingPayment && _pollError != null)
                    Text(
                      'Could not refresh payment status: $_pollError. Try again or enter the confirmed M-Pesa code.',
                    ),
                  if (awaitingPayment || stkFailed) ...[
                    const SizedBox(height: 14),
                    if (awaitingPayment) const LinearProgressIndicator(),
                    if (paymentId != null) ...[
                      const SizedBox(height: 8),
                      OutlinedButton.icon(
                        onPressed: () =>
                            _manualMpesaConfirmation(paymentId, data),
                        icon: const Icon(Icons.receipt_long_outlined),
                        label: const Text('Enter M-Pesa code'),
                      ),
                      if (stkFailed)
                        TextButton.icon(
                          onPressed: () => _retryStkPush(paymentId),
                          icon: const Icon(Icons.refresh),
                          label: const Text('Retry STK Push'),
                        ),
                    ],
                    TextButton.icon(
                      onPressed: _refreshSale,
                      icon: const Icon(Icons.sync),
                      label: const Text('Check payment status'),
                    ),
                  ],
                  const SizedBox(height: 20),
                  FilledButton.icon(
                    onPressed: () =>
                        context.go('/sales/${widget.saleId}/receipt'),
                    icon: const Icon(Icons.receipt_long_outlined),
                    label: const Text('View, print or share receipt'),
                  ),
                  TextButton(
                    onPressed: () => context.go('/sell'),
                    child: const Text('New sale'),
                  ),
                  TextButton(
                    onPressed: () => context.go('/dashboard'),
                    child: const Text('Back to dashboard'),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    ),
  );
}
