import 'dart:convert';
import 'dart:async';
import 'dart:math';

import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:dio/dio.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../core/api.dart';
import '../core/network/connectivity_provider.dart';
import '../core/storage/cart_store.dart';
import '../core/theme.dart';
import '../core/storage/offline_store.dart';
import '../features/sales/domain/sale_math.dart';
import '../features/sales/data/offline_sales_sync.dart';
import 'products_screen.dart' show BarcodeScanScreen;

class SellScreen extends ConsumerStatefulWidget {
  const SellScreen({
    super.key,
    this.paymentStep = false,
    this.initialCustomerId,
    this.initialProductId,
    this.initialScan = false,
  });
  final bool paymentStep;
  final String? initialCustomerId;
  final String? initialProductId;
  final bool initialScan;

  @override
  ConsumerState<SellScreen> createState() => _SellScreenState();
}

class _SellScreenState extends ConsumerState<SellScreen> {
  final _store = CartStore();
  final _search = TextEditingController();
  Timer? _searchDebounce;
  final _discount = TextEditingController();
  final _discountReason = TextEditingController();
  final _cashReceived = TextEditingController();
  final _mpesaPhone = TextEditingController();
  final _mpesaAmount = TextEditingController();
  final _mpesaReceipt = TextEditingController();
  final _paymentReference = TextEditingController();
  final Map<String, Map<String, dynamic>> _cart = {};
  final List<String> _recentProductIds = [];
  List<Map<String, dynamic>> _products = [], _customers = [], _categories = [];
  List<Map<String, dynamic>> _parked = [];
  bool _loading = true, _saving = false, _hasCachedProducts = false;
  bool _discountPercent = false;
  bool _mpesaMockEnabled = false, _mpesaStkEnabled = false;
  double _discountReasonThresholdPercent = 10;
  String? _loadError, _selectedCategory, _customerId, _overrideReason;
  String? _paymentConfigError;
  String _method = 'CASH';
  List<Map<String, dynamic>> _splitTenders = [];
  bool _manualMpesa = false;
  String? _checkoutKey, _checkoutFingerprint;
  String _role = '';
  String _cashierName = '';
  List<Map<String, dynamic>> _offlineSales = [];
  bool _initialProductHandled = false;
  late final Future<void> _restoreFuture;

  bool get _connected => ref
      .read(connectivityProvider)
      .maybeWhen(
        data: (results) =>
            results.any((value) => value != ConnectivityResult.none),
        orElse: () => true,
      );

  double get _subtotal =>
      SaleMath.subtotalCents(
        _cart.values.map(
          (item) => (numberValue(item['sellingPrice']), _qty(item)),
        ),
      ) /
      100;
  double get _discountInput => double.tryParse(_discount.text) ?? 0;
  double get _discountValue => _discountPercent
      ? double.parse((_subtotal * _discountInput / 100).toStringAsFixed(2))
      : _discountInput;
  double get _discountRate =>
      _subtotal <= 0 ? 0 : _discountValue * 100 / _subtotal;
  bool get _discountNeedsReason =>
      _discountValue > 0 && _discountRate > _discountReasonThresholdPercent;
  double get _total =>
      SaleMath.totalCents(
        SaleMath.subtotalCents(
          _cart.values.map(
            (item) => (numberValue(item['sellingPrice']), _qty(item)),
          ),
        ),
        _discountValue,
      ) /
      100;
  double get _cashValue => double.tryParse(_cashReceived.text) ?? 0;
  double get _splitPaid => _splitTenders.fold<double>(
    0,
    (sum, tender) =>
        sum + (double.tryParse(tender['amount']?.toString() ?? '') ?? 0),
  );
  double get _change => max(0, _cashValue - _total).toDouble();
  bool get _canOverride => _role == 'OWNER' || _role == 'MANAGER';

  Map<String, dynamic> _newTender(String method) => {
    'id': DateTime.now().microsecondsSinceEpoch.toString(),
    'method': method,
    'amount': '',
  };

  @override
  void initState() {
    super.initState();
    _customerId = widget.initialCustomerId;
    _restoreFuture = _restore();
    unawaited(_loadCheckoutConfig());
    _loadCatalog();
  }

  Future<void> _loadCheckoutConfig() async {
    try {
      final responses = await Future.wait([
        dio.get('/sales/config'),
        dio.get('/payments/mpesa/config'),
      ]);
      if (!mounted) return;
      final salesConfig = responses[0].data as Map;
      final mpesaConfig = responses[1].data as Map;
      setState(() {
        _discountReasonThresholdPercent = numberValue(
          salesConfig['discountReasonThresholdPercent'],
        ).toDouble();
        _mpesaMockEnabled = mpesaConfig['mockEnabled'] == true;
        _mpesaStkEnabled = mpesaConfig['stkEnabled'] == true;
        _paymentConfigError = null;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => _paymentConfigError = apiError(error));
    }
  }

  @override
  void dispose() {
    _search.dispose();
    _searchDebounce?.cancel();
    _discount.dispose();
    _discountReason.dispose();
    _cashReceived.dispose();
    _mpesaPhone.dispose();
    _mpesaAmount.dispose();
    _mpesaReceipt.dispose();
    _paymentReference.dispose();
    super.dispose();
  }

  Future<void> _restore() async {
    try {
      final active = await _store.loadActive();
      _parked = await _store.loadParked();
      _offlineSales = await OfflineStore().loadSalesQueueForCurrentUser();
      if (active != null) {
        final checkoutKey = active['checkoutKey']?.toString();
        if (_offlineSales.any((sale) => sale['id'] == checkoutKey)) {
          await _store.clearActive();
        } else {
          for (final raw in active['items'] as List? ?? []) {
            final item = Map<String, dynamic>.from(raw as Map);
            final id = item['id']?.toString();
            if (id != null) _cart[id] = item;
          }
          _method = active['method']?.toString() ?? 'CASH';
          _customerId = active['customerId']?.toString() ?? _customerId;
          _discount.text = active['discount']?.toString() ?? '';
          _discountReason.text = active['discountReason']?.toString() ?? '';
          _discountPercent = active['discountPercent'] == true;
          _cashReceived.text = active['cashReceived']?.toString() ?? '';
          _mpesaPhone.text = active['mpesaPhone']?.toString() ?? '';
          _manualMpesa = active['manualMpesa'] == true;
          _mpesaAmount.text = active['mpesaAmount']?.toString() ?? '';
          _mpesaReceipt.text = active['mpesaReceipt']?.toString() ?? '';
          _paymentReference.text = active['paymentReference']?.toString() ?? '';
          _splitTenders = (active['tenders'] as List? ?? [])
              .map((row) => Map<String, dynamic>.from(row as Map))
              .toList();
          _checkoutKey = active['checkoutKey']?.toString();
          _checkoutFingerprint = active['checkoutFingerprint']?.toString();
          _overrideReason = active['overrideReason']?.toString();
        }
      }
      if (mounted) setState(() {});
    } catch (_) {
      if (mounted) {
        _message(
          'Could not restore the saved cart. Start a new sale or retry.',
        );
      }
    }
  }

  Future<void> _persist() async {
    final state = <String, dynamic>{
      'items': _cart.values.toList(),
      'method': _method,
      'customerId': _customerId,
      'discount': _discount.text,
      'discountReason': _discountReason.text,
      'discountPercent': _discountPercent,
      'cashReceived': _cashReceived.text,
      'mpesaPhone': _mpesaPhone.text,
      'manualMpesa': _manualMpesa,
      'mpesaAmount': _mpesaAmount.text,
      'mpesaReceipt': _mpesaReceipt.text,
      'paymentReference': _paymentReference.text,
      'tenders': _splitTenders,
      'checkoutKey': _checkoutKey,
      'checkoutFingerprint': _checkoutFingerprint,
      'overrideReason': _overrideReason,
    };
    await _store.saveActive(state);
  }

  Future<void> _loadCatalog({bool showLoading = true}) async {
    if (showLoading && mounted) setState(() => _loading = true);
    try {
      if (!_connected) {
        throw DioException(requestOptions: RequestOptions(path: '/products'));
      }
      final responses = await Future.wait([
        dio.get(
          '/products',
          queryParameters: {
            if (_search.text.trim().isNotEmpty) 'search': _search.text.trim(),
            if (_selectedCategory != null && _selectedCategory!.isNotEmpty)
              'categoryId': _selectedCategory,
            'stockStatus': 'ALL',
            'page': 1,
            'limit': 30,
          },
        ),
        dio.get('/categories'),
        dio.get('/customers'),
        dio.get('/auth/me'),
      ]);
      _products = ((responses[0].data as Map)['data'] as List)
          .map((row) => Map<String, dynamic>.from(row as Map))
          .toList();
      _categories = (responses[1].data as List)
          .map((row) => Map<String, dynamic>.from(row as Map))
          .toList();
      _customers = (responses[2].data as List)
          .map((row) => Map<String, dynamic>.from(row as Map))
          .toList();
      final user = responses[3].data as Map;
      _role = user['role']?.toString() ?? '';
      _cashierName = user['fullName']?.toString() ?? '';
      _loadError = null;
      _hasCachedProducts = false;
      await _store.saveProducts(_products);
      if (_customerId != null &&
          !_customers.any((c) => c['id'] == _customerId)) {
        _customerId = null;
      }
    } catch (error) {
      _loadError = apiError(error);
      try {
        final cached = await _store.loadProducts();
        if (cached.isNotEmpty) {
          _products = cached;
          _hasCachedProducts = true;
        } else {
          final catalog = await _store.loadCatalog();
          if (catalog != null) {
            _products = (catalog['products'] as List? ?? [])
                .map((row) => Map<String, dynamic>.from(row as Map))
                .toList();
            _categories = (catalog['categories'] as List? ?? [])
                .map((row) => Map<String, dynamic>.from(row as Map))
                .toList();
            _hasCachedProducts = _products.isNotEmpty;
          }
        }
      } catch (_) {
        _loadError =
            'The saved catalog could not be opened. Reconnect and try again.';
      }
      if (_search.text.trim().isNotEmpty) {
        final term = _search.text.trim().toLowerCase();
        _products = _products.where((product) {
          return [product['name'], product['sku'], product['barcode']].any(
            (value) => value?.toString().toLowerCase().contains(term) == true,
          );
        }).toList();
      }
    }
    if (_cashReceived.text.isEmpty && _method == 'CASH' && _cart.isNotEmpty) {
      _cashReceived.text = _total.toStringAsFixed(2);
    }
    if (mounted) setState(() => _loading = false);
    if (!_initialProductHandled &&
        (widget.initialProductId != null || widget.initialScan)) {
      _initialProductHandled = true;
      await _restoreFuture;
      if (!mounted) return;
      if (widget.initialScan) {
        await _scanBarcode();
      } else {
        final cached = _products
            .where(
              (product) => product['id']?.toString() == widget.initialProductId,
            )
            .firstOrNull;
        if (cached != null) {
          await _add(cached);
        } else if (_loadError == null) {
          try {
            final product = Map<String, dynamic>.from(
              (await dio.get('/products/${widget.initialProductId}')).data
                  as Map,
            );
            if (mounted) await _add(product);
          } catch (error) {
            if (mounted) _message(apiError(error));
          }
        } else if (mounted) {
          _message(
            'This product is not saved on this device. Reconnect to sell it.',
          );
        }
      }
    }
  }

  void _message(String value) => ScaffoldMessenger.of(
    context,
  ).showSnackBar(SnackBar(content: Text(value)));

  Future<void> _refreshOfflineSales() async {
    final queued = await OfflineStore().loadSalesQueueForCurrentUser();
    if (mounted) setState(() => _offlineSales = queued);
  }

  double _qty(Map<String, dynamic> item) =>
      numberValue(item['_qty']).toDouble();
  double _available(Map<String, dynamic> item) =>
      numberValue(item['quantity']).toDouble();

  Future<String?> _confirmNegativeStock() async {
    if (!_canOverride) return null;
    final reason = TextEditingController();
    final result = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Allow negative stock?'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Text(
              'This sale will take the product below zero. Enter a reason; the manager and time will be recorded.',
            ),
            const SizedBox(height: 12),
            TextField(
              controller: reason,
              autofocus: true,
              maxLength: 200,
              decoration: const InputDecoration(
                labelText: 'Reason',
                hintText: 'For example, stock count is being corrected',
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
              final value = reason.text.trim();
              if (value.length < 3) {
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(
                    content: Text('Enter a reason with at least 3 characters.'),
                  ),
                );
                return;
              }
              Navigator.pop(context, value);
            },
            child: const Text('Allow this sale'),
          ),
        ],
      ),
    );
    reason.dispose();
    return result;
  }

  Future<void> _setQuantity(
    Map<String, dynamic> product,
    double quantity,
  ) async {
    final id = product['id'].toString();
    if (quantity <= 0) {
      setState(() => _cart.remove(id));
      await _persist();
      return;
    }
    if (quantity > _available(product)) {
      if (!_canOverride) {
        _message(
          _available(product) <= 0
              ? 'This product is out of stock.'
              : 'Only ${_available(product)} available.',
        );
        return;
      }
      if (_overrideReason?.trim().isNotEmpty != true) {
        final reason = await _confirmNegativeStock();
        if (reason == null) return;
        _overrideReason = reason;
      }
    }
    setState(() {
      _cart[id] = {...product, '_qty': quantity};
      _recentProductIds.remove(id);
      _recentProductIds.insert(0, id);
      if (_recentProductIds.length > 6) _recentProductIds.removeLast();
      if (_cart.values.every((item) => _qty(item) <= _available(item))) {
        _overrideReason = null;
      }
    });
    await _persist();
  }

  Future<void> _add(Map<String, dynamic> product) async {
    if (product['variantId'] == null) {
      final existing = _cart[product['id'].toString()];
      if (existing != null) {
        await _setQuantity(existing, _qty(existing) + 1);
        return;
      }
      if (_connected) {
        try {
          final variants =
              ((await dio.get('/products/${product['id']}/variants')).data
                      as List)
                  .where((value) => (value as Map)['active'] != false)
                  .toList();
          if (variants.isNotEmpty && mounted) {
            final selected = await showModalBottomSheet<Map<String, dynamic>>(
              context: context,
              showDragHandle: true,
              builder: (context) => SafeArea(
                child: ListView(
                  shrinkWrap: true,
                  children: [
                    const ListTile(title: Text('Choose size or type')),
                    ...variants.map((value) {
                      final row = Map<String, dynamic>.from(value as Map);
                      return ListTile(
                        title: Text(row['name']?.toString() ?? 'Variant'),
                        subtitle: Text(
                          '${row['quantity'] ?? 0} available · ${kes(numberValue(row['sellingPrice']))}',
                        ),
                        onTap: () => Navigator.pop(context, {
                          ...row,
                          'id': row['id'],
                          'variantId': row['id'],
                          'parentProductId': product['id'],
                          'name': '${product['name']} · ${row['name']}',
                        }),
                      );
                    }),
                  ],
                ),
              ),
            );
            if (selected == null) return;
            product = selected;
          }
        } catch (error) {
          _message(apiError(error));
          return;
        }
      }
    }
    if (_connected && product['variantId'] == null) {
      try {
        final baseUnit = product['unit'].toString();
        final rows =
            (await dio.get(
                  '/unit-conversions',
                  queryParameters: {'productId': product['id']},
                )).data
                as List;
        final choices = <Map<String, dynamic>>[
          {'unit': baseUnit, 'factor': 1.0},
        ];
        for (final value in rows) {
          final row = value as Map;
          if (row['productId'] != null &&
              row['productId']?.toString() != product['id'].toString()) {
            continue;
          }
          final multiplier = numberValue(row['multiplier']).toDouble();
          if (row['toUnit'] == baseUnit) {
            choices.add({
              'unit': row['fromUnit'].toString(),
              'factor': multiplier,
            });
          }
          if (row['fromUnit'] == baseUnit && multiplier != 0) {
            choices.add({
              'unit': row['toUnit'].toString(),
              'factor': 1 / multiplier,
            });
          }
        }
        if (choices.length > 1 && mounted) {
          final choice = await showModalBottomSheet<Map<String, dynamic>>(
            context: context,
            showDragHandle: true,
            builder: (context) => SafeArea(
              child: ListView(
                shrinkWrap: true,
                children: [
                  const ListTile(title: Text('Choose selling unit')),
                  for (final option in choices)
                    ListTile(
                      title: Text(option['unit'].toString()),
                      subtitle: Text(
                        '${kes(numberValue(product['sellingPrice']) * (option['factor'] as double))} each',
                      ),
                      onTap: () => Navigator.pop(context, option),
                    ),
                ],
              ),
            ),
          );
          if (choice == null) return;
          final factor = choice['factor'] as double;
          product = {
            ...product,
            'unit': choice['unit'],
            '_saleUnit': choice['unit'],
            '_unitFactor': factor,
            'sellingPrice': numberValue(product['sellingPrice']) * factor,
            'quantity': numberValue(product['quantity']) / factor,
          };
        }
      } catch (error) {
        _message(apiError(error));
        return;
      }
    }
    final id = product['id'].toString();
    await _setQuantity(product, (_cart[id] == null ? 0 : _qty(_cart[id]!)) + 1);
  }

  Future<void> _editQuantity(Map<String, dynamic> item) async {
    final controller = TextEditingController(text: _qty(item).toString());
    final quantity = await showDialog<double>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('Quantity · ${item['name']}'),
        content: TextField(
          controller: controller,
          autofocus: true,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(
            labelText: 'Quantity (${item['unit'] ?? 'units'})',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () =>
                Navigator.pop(context, double.tryParse(controller.text)),
            child: const Text('Update'),
          ),
        ],
      ),
    );
    controller.dispose();
    if (quantity != null) {
      if (quantity * 1000 != (quantity * 1000).roundToDouble()) {
        _message('Quantity supports up to three decimal places.');
        return;
      }
      await _setQuantity(item, quantity);
    }
  }

  Future<void> _editPrice(Map<String, dynamic> item) async {
    final id = item['id']?.toString();
    if (id == null || !_cart.containsKey(id)) return;
    final regularPrice = numberValue(
      item['_baseSellingPrice'] ?? item['sellingPrice'],
    ).toDouble();
    final price = TextEditingController(
      text: numberValue(item['sellingPrice']).toStringAsFixed(2),
    );
    final reason = TextEditingController(
      text: item['_priceOverrideReason']?.toString() ?? '',
    );
    final result = await showDialog<(double, String)>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text('Edit price · ${item['name'] ?? 'Product'}'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('Regular price: ${kes(regularPrice)}'),
            const SizedBox(height: 12),
            TextField(
              controller: price,
              autofocus: true,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: const InputDecoration(labelText: 'Unit price (KES)'),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: reason,
              textCapitalization: TextCapitalization.sentences,
              maxLength: 200,
              decoration: const InputDecoration(
                labelText: 'Reason for price change',
                hintText: 'For example, agreed customer price',
              ),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, (regularPrice, '')),
            child: const Text('Use regular price'),
          ),
          FilledButton(
            onPressed: () {
              final enteredPrice = double.tryParse(price.text.trim());
              if (enteredPrice == null ||
                  !enteredPrice.isFinite ||
                  enteredPrice <= 0) {
                _message('Enter a price greater than zero.');
                return;
              }
              if ((enteredPrice - regularPrice).abs() >= 0.005 &&
                  reason.text.trim().length < 3) {
                _message('Add a short reason for changing this price.');
                return;
              }
              Navigator.pop(dialogContext, (enteredPrice, reason.text.trim()));
            },
            child: const Text('Save price'),
          ),
        ],
      ),
    );
    price.dispose();
    reason.dispose();
    if (result == null || !mounted) return;
    final (newPrice, overrideReason) = result;
    setState(() {
      final current = _cart[id]!;
      if ((newPrice - regularPrice).abs() < 0.005) {
        _cart[id] = {...current, 'sellingPrice': regularPrice}
          ..remove('_baseSellingPrice')
          ..remove('_unitPriceOverride')
          ..remove('_priceOverrideReason');
      } else {
        _cart[id] = {
          ...current,
          '_baseSellingPrice': regularPrice,
          'sellingPrice': newPrice,
          '_unitPriceOverride': newPrice,
          '_priceOverrideReason': overrideReason,
        };
      }
    });
    await _persist();
  }

  Future<void> _clearCart() async {
    if (_cart.isEmpty) return;
    final clear = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Clear this cart?'),
        content: const Text(
          'All current items and this sale’s discount will be removed.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Keep cart'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Clear cart'),
          ),
        ],
      ),
    );
    if (clear != true) return;
    setState(() {
      _cart.clear();
      _discount.clear();
      _discountReason.clear();
      _discountPercent = false;
      _cashReceived.clear();
      _mpesaPhone.clear();
      _mpesaAmount.clear();
      _mpesaReceipt.clear();
      _paymentReference.clear();
      _splitTenders.clear();
      _manualMpesa = false;
      _checkoutKey = null;
      _checkoutFingerprint = null;
      _overrideReason = null;
    });
    await _persist();
  }

  Future<void> _parkCart() async {
    if (_cart.isEmpty) {
      _message('Add items before parking this sale.');
      return;
    }
    final parked = await _store.loadParked();
    parked.insert(0, {
      'id': DateTime.now().microsecondsSinceEpoch.toString(),
      'label': 'Sale · ${DateTime.now().toLocal()}',
      'items': _cart.values.toList(),
      'method': _method,
      'customerId': _customerId,
      'discount': _discount.text,
      'discountReason': _discountReason.text,
      'discountPercent': _discountPercent,
      'cashReceived': _cashReceived.text,
      'mpesaPhone': _mpesaPhone.text,
      'manualMpesa': _manualMpesa,
      'mpesaAmount': _mpesaAmount.text,
      'mpesaReceipt': _mpesaReceipt.text,
      'paymentReference': _paymentReference.text,
      'tenders': _splitTenders,
      'overrideReason': _overrideReason,
    });
    await _store.saveParked(parked);
    setState(() {
      _parked = parked;
      _cart.clear();
      _method = 'CASH';
      _customerId = null;
      _discount.clear();
      _discountReason.clear();
      _discountPercent = false;
      _cashReceived.clear();
      _mpesaPhone.clear();
      _mpesaAmount.clear();
      _mpesaReceipt.clear();
      _paymentReference.clear();
      _splitTenders.clear();
      _manualMpesa = false;
      _overrideReason = null;
      _checkoutKey = null;
      _checkoutFingerprint = null;
    });
    await _persist();
    _message('Sale parked on this device. It has not been sent to StockPesa.');
  }

  Future<void> _openParked() async {
    final parked = await _store.loadParked();
    if (!mounted) return;
    if (parked.isEmpty) {
      _message('No parked sales on this device.');
      return;
    }
    final selected = await showModalBottomSheet<Map<String, dynamic>>(
      context: context,
      showDragHandle: true,
      builder: (context) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            const ListTile(
              title: Text(
                'Parked sales',
                style: TextStyle(fontWeight: FontWeight.w800),
              ),
            ),
            for (final row in parked)
              ListTile(
                leading: const Icon(Icons.pause_circle_outline),
                title: Text(row['label']?.toString() ?? 'Parked sale'),
                subtitle: Text(
                  '${(row['items'] as List? ?? []).length} products · KES ${_parkedTotal(row).toStringAsFixed(2)}',
                ),
                onTap: () => Navigator.pop(context, row),
              ),
          ],
        ),
      ),
    );
    if (selected == null) return;
    final remaining = parked
        .where((row) => row['id'] != selected['id'])
        .toList();
    if (_cart.isNotEmpty) {
      remaining.insert(0, {
        'id': DateTime.now().microsecondsSinceEpoch.toString(),
        'label': 'Sale · ${DateTime.now().toLocal()}',
        'items': _cart.values.toList(),
        'method': _method,
        'customerId': _customerId,
        'discount': _discount.text,
        'discountReason': _discountReason.text,
        'discountPercent': _discountPercent,
        'cashReceived': _cashReceived.text,
        'mpesaPhone': _mpesaPhone.text,
        'manualMpesa': _manualMpesa,
        'mpesaAmount': _mpesaAmount.text,
        'mpesaReceipt': _mpesaReceipt.text,
        'paymentReference': _paymentReference.text,
        'tenders': _splitTenders,
        'overrideReason': _overrideReason,
      });
    }
    await _store.saveParked(remaining);
    setState(() {
      _cart
        ..clear()
        ..addEntries(
          (selected['items'] as List).map((row) {
            final item = Map<String, dynamic>.from(row as Map);
            return MapEntry(item['id'].toString(), item);
          }),
        );
      _method = selected['method']?.toString() ?? 'CASH';
      _customerId = selected['customerId']?.toString();
      _discount.text = selected['discount']?.toString() ?? '';
      _discountReason.text = selected['discountReason']?.toString() ?? '';
      _discountPercent = selected['discountPercent'] == true;
      _cashReceived.text = selected['cashReceived']?.toString() ?? '';
      _mpesaPhone.text = selected['mpesaPhone']?.toString() ?? '';
      _manualMpesa = selected['manualMpesa'] == true;
      _mpesaAmount.text = selected['mpesaAmount']?.toString() ?? '';
      _mpesaReceipt.text = selected['mpesaReceipt']?.toString() ?? '';
      _paymentReference.text = selected['paymentReference']?.toString() ?? '';
      _splitTenders = (selected['tenders'] as List? ?? [])
          .map((row) => Map<String, dynamic>.from(row as Map))
          .toList();
      _overrideReason = selected['overrideReason']?.toString();
      _parked = remaining;
      _checkoutKey = null;
      _checkoutFingerprint = null;
    });
    await _persist();
    if (widget.paymentStep && mounted) context.go('/sell');
  }

  double _parkedTotal(Map<String, dynamic> row) {
    final subtotal = (row['items'] as List? ?? []).fold<double>(0, (
      sum,
      value,
    ) {
      final item = value as Map;
      return sum +
          numberValue(item['sellingPrice']) * numberValue(item['_qty']);
    });
    final discountInput = numberValue(row['discount']).toDouble();
    final discount = row['discountPercent'] == true
        ? subtotal * discountInput / 100
        : discountInput;
    return max(0, subtotal - discount).toDouble();
  }

  Future<void> _scanBarcode() async {
    final code = await Navigator.push<String>(
      context,
      MaterialPageRoute(builder: (_) => const BarcodeScanScreen()),
    );
    if (code == null || !mounted) return;
    try {
      final product = Map<String, dynamic>.from(
        (await dio.get(
              '/products/lookup',
              queryParameters: {'barcode': code},
            )).data
            as Map,
      );
      await _add(product);
    } catch (error) {
      final cached = _products
          .where((product) => product['barcode']?.toString() == code)
          .firstOrNull;
      if (cached != null) {
        _message(
          'Using the saved product record. Stock will be checked when online.',
        );
        await _add(cached);
      } else if (error is DioException && error.response?.statusCode == 404) {
        _message('Barcode not found. Add a product with this barcode.');
        if (mounted) {
          context.go('/products/add?barcode=${Uri.encodeComponent(code)}');
        }
      } else if (!_connected) {
        _message(
          'This barcode is not in the saved catalog. Reconnect to look it up.',
        );
      } else {
        _message(apiError(error));
      }
    }
  }

  void _continueToPayment() {
    if (_cart.isEmpty) {
      _message('Add products to the cart first.');
      return;
    }
    if (_discountNeedsReason && _discountReason.text.trim().length < 3) {
      _message(
        'A discount above ${_discountReasonThresholdPercent.toStringAsFixed(0)}% needs a reason.',
      );
      return;
    }
    if (!_discountInput.isFinite ||
        _discountInput < 0 ||
        (_discountPercent
            ? _discountInput > 100
            : _discountInput > _subtotal)) {
      _message(
        _discountPercent
            ? 'Discount must be between 0 and 100%.'
            : 'Discount must be between zero and the subtotal.',
      );
      return;
    }
    _persist();
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (context) => FractionallySizedBox(
        heightFactor: .94,
        child: _buildPaymentStep(_connected),
      ),
    );
  }

  Future<void> _createCustomer() async {
    final name = TextEditingController(),
        phone = TextEditingController(),
        limit = TextEditingController();
    final customer = await showDialog<Map<String, dynamic>>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Add customer'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: name,
              decoration: const InputDecoration(labelText: 'Name'),
            ),
            TextField(
              controller: phone,
              keyboardType: TextInputType.phone,
              decoration: const InputDecoration(labelText: 'Phone (optional)'),
            ),
            TextField(
              controller: limit,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: InputDecoration(labelText: 'Credit limit (optional)'),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () async {
              if (name.text.trim().isEmpty) {
                _message('Enter the customer name.');
                return;
              }
              final creditLimit = limit.text.trim().isEmpty
                  ? null
                  : double.tryParse(limit.text.trim());
              if (limit.text.trim().isNotEmpty &&
                  (creditLimit == null || creditLimit < 0)) {
                _message('Enter a valid non-negative credit limit.');
                return;
              }
              try {
                final response = await dio.post(
                  '/customers',
                  data: {
                    'name': name.text.trim(),
                    'phone': phone.text.trim().isEmpty
                        ? null
                        : phone.text.trim(),
                    'creditLimit': ?creditLimit,
                  },
                );
                if (context.mounted) {
                  Navigator.pop(
                    context,
                    Map<String, dynamic>.from(response.data as Map),
                  );
                }
              } catch (error) {
                if (context.mounted) _message(apiError(error));
              }
            },
            child: const Text('Save customer'),
          ),
        ],
      ),
    );
    name.dispose();
    phone.dispose();
    limit.dispose();
    if (customer != null && mounted) {
      setState(() {
        _customers.add(customer);
        _customerId = customer['id']?.toString();
      });
      await _persist();
    }
  }

  Future<void> _selectCustomer() async {
    final search = TextEditingController();
    final selected = await showModalBottomSheet<String>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (context) => StatefulBuilder(
        builder: (context, setSheetState) {
          final term = search.text.trim().toLowerCase();
          final customers = _customers.where((customer) {
            return term.isEmpty ||
                customer['name']?.toString().toLowerCase().contains(term) ==
                    true ||
                customer['phone']?.toString().toLowerCase().contains(term) ==
                    true;
          }).toList();
          return SafeArea(
            child: SizedBox(
              height: MediaQuery.sizeOf(context).height * .75,
              child: Column(
                children: [
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
                    child: TextField(
                      controller: search,
                      autofocus: true,
                      onChanged: (_) => setSheetState(() {}),
                      decoration: const InputDecoration(
                        hintText: 'Search name or phone',
                        prefixIcon: Icon(Icons.search),
                      ),
                    ),
                  ),
                  ListTile(
                    leading: const Icon(Icons.person_outline),
                    title: const Text('Walk-in customer'),
                    onTap: () => Navigator.pop(context, '__walkin__'),
                  ),
                  ListTile(
                    leading: const Icon(Icons.person_add_alt_1),
                    title: const Text('Add customer'),
                    onTap: () => Navigator.pop(context, '__add__'),
                  ),
                  const Divider(height: 1),
                  Expanded(
                    child: ListView.builder(
                      itemCount: customers.length,
                      itemBuilder: (context, index) {
                        final customer = customers[index];
                        return ListTile(
                          title: Text(
                            customer['name']?.toString() ?? 'Customer',
                          ),
                          subtitle: Text(
                            '${customer['phone'] ?? 'No phone'} · Due ${kes(numberValue(customer['balance']))}',
                          ),
                          onTap: () => Navigator.pop(
                            context,
                            customer['id']?.toString(),
                          ),
                        );
                      },
                    ),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
    search.dispose();
    if (selected == null || !mounted) return;
    if (selected == '__add__') {
      await _createCustomer();
      return;
    }
    setState(() {
      _customerId = selected == '__walkin__' ? null : selected;
      if (_mpesaPhone.text.trim().isEmpty && _customerId != null) {
        _mpesaPhone.text =
            _customers
                .where((row) => row['id']?.toString() == _customerId)
                .firstOrNull?['phone']
                ?.toString() ??
            '';
      }
    });
    await _persist();
  }

  Future<void> _checkout() async {
    final connected = _connected;
    if (_cart.isEmpty) {
      _message('The cart is empty.');
      return;
    }
    if (!_discountInput.isFinite ||
        _discountInput < 0 ||
        (_discountPercent
            ? _discountInput > 100
            : _discountInput > _subtotal)) {
      _message('Discount must be between zero and the subtotal.');
      return;
    }
    if (_discountNeedsReason && _discountReason.text.trim().length < 3) {
      _message(
        'A discount above ${_discountReasonThresholdPercent.toStringAsFixed(0)}% needs a reason.',
      );
      return;
    }
    if (_method == 'CREDIT' && _customerId == null) {
      _message('Select or add a customer for a credit sale.');
      return;
    }
    if (!connected && _method != 'CASH') {
      _message(
        'Only cash sales can be saved offline. Reconnect for other payments.',
      );
      return;
    }
    final customer = _customers
        .where((row) => row['id'] == _customerId)
        .firstOrNull;
    final paid = switch (_method) {
      'CREDIT' => 0.0,
      'CASH' => min(_cashValue, _total).toDouble(),
      'MPESA' when _manualMpesa =>
        double.tryParse(_mpesaAmount.text.trim()) ?? 0.0,
      'SPLIT' => _splitPaid,
      _ => _total,
    };
    if (!paid.isFinite || paid < 0) {
      _message('Enter a valid payment amount.');
      return;
    }
    if (!connected && (_method != 'CASH' || paid < _total)) {
      _message('Offline sales must be paid in full with cash.');
      return;
    }
    if (_method == 'MPESA' && _manualMpesa) {
      final receipt = _mpesaReceipt.text.trim();
      if (!RegExp(r'^[A-Za-z0-9]{6,32}$').hasMatch(receipt)) {
        _message(
          'Enter a valid M-Pesa receipt number (6–32 letters or digits).',
        );
        return;
      }
      if (paid <= 0 || paid > _total) {
        _message(
          'Enter an M-Pesa amount greater than zero and no more than the sale total.',
        );
        return;
      }
    }
    if (_method == 'SPLIT') {
      final methods = _splitTenders
          .map((tender) => tender['method']?.toString())
          .toSet();
      if (_splitTenders.length < 2 || methods.length < 2) {
        _message('Choose at least two different payment methods.');
        return;
      }
      for (final tender in _splitTenders) {
        final method = tender['method']?.toString();
        final amount = double.tryParse(tender['amount']?.toString() ?? '');
        if (amount == null || !amount.isFinite || amount <= 0) {
          _message('Enter an amount above zero for every payment method.');
          return;
        }
        if (method == 'MPESA' &&
            !RegExp(
              r'^[A-Za-z0-9]{6,32}$',
            ).hasMatch(tender['mpesaReceiptNumber']?.toString() ?? '')) {
          _message('Enter a valid M-Pesa confirmation code for the payment.');
          return;
        }
        if ((method == 'BANK' || method == 'CARD') &&
            (tender['reference']?.toString().trim().isEmpty ?? true)) {
          _message(
            'Enter a reference for the ${method!.toLowerCase()} payment.',
          );
          return;
        }
      }
      if (_splitPaid > _total) {
        _message('Split payment amounts cannot exceed the sale total.');
        return;
      }
    }
    final balance = _total - paid;
    if (balance > 0 && _customerId == null) {
      _message('Select a customer to record the unpaid balance.');
      return;
    }
    if (customer != null &&
        customer['creditLimit'] != null &&
        numberValue(customer['balance']) + balance >
            numberValue(customer['creditLimit'])) {
      _message('This sale would exceed ${customer['name']}’s credit limit.');
      return;
    }
    Map<String, dynamic>? mpesaConfig;
    if (_method == 'MPESA' && !_manualMpesa) {
      try {
        final config = Map<String, dynamic>.from(
          (await dio.get('/payments/mpesa/config')).data as Map,
        );
        mpesaConfig = config;
        if (mounted) {
          setState(() {
            _mpesaMockEnabled = config['mockEnabled'] == true;
            _mpesaStkEnabled = config['stkEnabled'] == true;
          });
        }
        if (config['mockEnabled'] != true && config['stkEnabled'] != true) {
          _message(
            'M-Pesa STK Push is not configured. Choose manual confirmation or another payment method.',
          );
          return;
        }
        if (mpesaConfig['stkEnabled'] == true) {
          final phone = _mpesaPhone.text.trim().replaceAll(
            RegExp(r'[\s()-]'),
            '',
          );
          if (!RegExp(r'^(?:\+?254|0)[17]\d{8}$').hasMatch(phone)) {
            _message('Enter a valid Kenyan phone number for STK Push.');
            return;
          }
        }
      } catch (error) {
        _message(apiError(error));
        return;
      }
    }
    if ((_method == 'BANK' || _method == 'CARD') &&
        _paymentReference.text.trim().isEmpty) {
      _message(
        'Enter the ${_method == 'BANK' ? 'bank transfer' : 'card'} reference.',
      );
      return;
    }
    if (_cart.values.any((item) => _qty(item) > _available(item)) &&
        (!_canOverride || (_overrideReason?.trim().isNotEmpty != true))) {
      _message(
        _canOverride
            ? 'Confirm the negative stock override before checkout.'
            : 'A cashier cannot sell more than available stock.',
      );
      return;
    }

    final request = <String, dynamic>{
      'items': _cart.values
          .map(
            (item) => {
              if (item['variantId'] != null)
                'variantId': item['variantId']
              else
                'productId': item['id'],
              if (item['_saleUnit'] != null) 'unit': item['_saleUnit'],
              'quantity': _qty(item),
              if (item['_unitPriceOverride'] != null)
                'unitPriceOverride': numberValue(item['_unitPriceOverride']),
              if (item['_priceOverrideReason'] != null)
                'priceOverrideReason': item['_priceOverrideReason'],
            },
          )
          .toList(),
      'method': _method == 'SPLIT' ? 'CASH' : _method,
      'amountPaid': paid,
      if (_method == 'SPLIT')
        'tenders': _splitTenders
            .map(
              (tender) => {
                'method': tender['method'],
                'amount': double.parse(tender['amount'].toString()),
                if (tender['method'] == 'MPESA')
                  'mpesaReceiptNumber': tender['mpesaReceiptNumber']
                      .toString()
                      .trim()
                      .toUpperCase(),
                if (tender['method'] == 'BANK' || tender['method'] == 'CARD')
                  'reference': tender['reference'].toString().trim(),
              },
            )
            .toList(),
      if (_method == 'MPESA' && _manualMpesa)
        'mpesaReceiptNumber': _mpesaReceipt.text.trim().toUpperCase(),
      if ((_method == 'BANK' || _method == 'CARD') &&
          _paymentReference.text.trim().isNotEmpty)
        'paymentReference': _paymentReference.text.trim(),
      if (_customerId != null) 'customerId': _customerId,
      if (_discountValue > 0)
        'discount': double.parse(_discountValue.toStringAsFixed(2)),
      if (_discountValue > 0 && _discountReason.text.trim().isNotEmpty)
        'discountReason': _discountReason.text.trim(),
      if (_overrideReason != null) 'overrideReason': _overrideReason,
    };
    final fingerprint = jsonEncode(request);
    if (_checkoutKey == null || _checkoutFingerprint != fingerprint) {
      _checkoutKey = List.generate(
        32,
        (_) => Random.secure().nextInt(16).toRadixString(16),
      ).join();
      _checkoutFingerprint = fingerprint;
      await _persist();
    }
    setState(() => _saving = true);
    try {
      if (!connected) {
        await _saveOfflineCashSale(request);
        return;
      }
      final response = await dio.post(
        '/sales',
        data: request,
        options: Options(headers: {'Idempotency-Key': _checkoutKey}),
      );
      final sale = Map<String, dynamic>.from(response.data as Map);
      if (_method == 'MPESA' && !_manualMpesa) {
        final payment = (sale['payments'] as List? ?? []).firstOrNull;
        if (payment != null && payment['status'] == 'PENDING') {
          if (mpesaConfig?['mockEnabled'] == true) {
            await dio.post('/payments/mpesa/mock/${payment['id']}/confirm');
          } else if (mpesaConfig?['stkEnabled'] == true) {
            try {
              await dio.post(
                '/payments/mpesa/${payment['id']}/stk-push',
                data: {'phone': _mpesaPhone.text.trim()},
              );
            } catch (error) {
              await _store.clearActive();
              if (!mounted) return;
              context.go(
                '/sell/success/${sale['id']}',
                extra: {
                  'method': 'MPESA',
                  'paymentId': payment['id'],
                  'stkPush': true,
                  'paymentStartError': apiError(error),
                },
              );
              return;
            }
            await _store.clearActive();
            if (!mounted) return;
            context.go(
              '/sell/success/${sale['id']}',
              extra: {
                'method': 'MPESA',
                'paymentId': payment['id'],
                'stkPush': true,
              },
            );
            return;
          }
        }
      }
      await HapticFeedback.mediumImpact();
      await _store.clearActive();
      if (!mounted) return;
      context.go(
        '/sell/success/${sale['id']}',
        extra: {'method': _method, 'cashReceived': _cashValue},
      );
    } catch (error) {
      if (error is DioException &&
          error.response == null &&
          _method == 'CASH' &&
          _cashValue >= _total) {
        try {
          await _saveOfflineCashSale(request);
        } catch (storageError) {
          _message('Sale was not saved offline: ${apiError(storageError)}');
        }
      } else {
        _message(apiError(error));
      }
      // The request key and cart stay saved so a manual retry cannot duplicate a sale.
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _saveOfflineCashSale(Map<String, dynamic> request) async {
    final cashReceived = _cashValue;
    final changeDue = _change;
    final saleTotal = _total;
    final identity = await OfflineStore().loadIdentity();
    if (identity == null ||
        identity['id'] == null ||
        identity['businessId'] == null) {
      throw StateError(
        'Reconnect once to prepare this device before recording offline sales.',
      );
    }
    final operationId = _checkoutKey;
    if (operationId == null) {
      throw StateError(
        'Sale reference is missing. Keep the cart and try again.',
      );
    }
    await OfflineStore().enqueueOfflineSale({
      'id': operationId,
      'request': request,
      'userId': identity['id'],
      'businessId': identity['businessId'],
      'status': 'pending',
      'createdAt': DateTime.now().toIso8601String(),
      'total': saleTotal,
      'cashReceived': cashReceived,
      'change': changeDue,
      'items': _cart.values
          .map(
            (item) => {
              'name': item['name'],
              'quantity': _qty(item),
              'unit': item['_saleUnit'] ?? item['unit'],
              'unitPrice': item['sellingPrice'],
            },
          )
          .toList(),
    });
    try {
      await _applyOfflineStock();
    } catch (error) {
      if (mounted) {
        _message(
          'Sale saved; cached stock could not be updated: ${apiError(error)}',
        );
      }
    }
    try {
      await _store.clearActive();
    } catch (error) {
      if (mounted) {
        _message('Sale saved. The cart will be cleared when you reopen Sell.');
      }
    }
    if (mounted) {
      setState(() {
        _offlineSales = [
          ..._offlineSales,
          {
            'id': operationId,
            'status': 'pending',
            'total': _total,
            'createdAt': DateTime.now().toIso8601String(),
          },
        ];
        _cart.clear();
        _discount.clear();
        _discountReason.clear();
        _discountPercent = false;
        _cashReceived.clear();
        _mpesaPhone.clear();
        _mpesaAmount.clear();
        _mpesaReceipt.clear();
        _paymentReference.clear();
        _manualMpesa = false;
        _splitTenders.clear();
        _customerId = null;
        _checkoutKey = null;
        _checkoutFingerprint = null;
        _overrideReason = null;
      });
    }
    await _persist();
    await HapticFeedback.mediumImpact();
    if (!mounted) return;
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Row(
          children: [
            Icon(Icons.cloud_upload_outlined, color: C.warn),
            SizedBox(width: 10),
            Expanded(child: Text('Sale saved on this device')),
          ],
        ),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Local receipt · ${operationId.substring(0, 8).toUpperCase()}',
            ),
            const SizedBox(height: 8),
            Text('Total ${kes(saleTotal)}'),
            Text(
              'Cash received ${kes(cashReceived)} · Change ${kes(changeDue)}',
            ),
            const SizedBox(height: 8),
            const Text(
              'Not synced yet. Keep this screen open or reconnect; StockPesa will send the sale once the connection returns.',
            ),
          ],
        ),
        actions: [
          FilledButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Ready for next sale'),
          ),
        ],
      ),
    );
  }

  Future<void> _applyOfflineStock() async {
    final updated = _products.map((product) {
      final item = _cart[product['id']?.toString()];
      if (item == null || item['variantId'] != null) return product;
      final factor = numberValue(item['_unitFactor']).toDouble();
      return {
        ...product,
        'quantity':
            numberValue(product['quantity']) -
            _qty(item) * (factor == 0 ? 1 : factor),
      };
    }).toList();
    _products = updated;
    await _store.saveProducts(updated);
    await _store.saveCatalog(updated, _categories);
  }

  @override
  Widget build(BuildContext context) {
    ref.listen(connectivityProvider, (_, next) {
      final connected = next.asData?.value.any(
        (value) => value != ConnectivityResult.none,
      );
      if (connected == true) {
        unawaited(() async {
          await ref.read(offlineSalesSyncProvider).syncPending();
          await _refreshOfflineSales();
        }());
      }
    });
    final connected = ref
        .watch(connectivityProvider)
        .maybeWhen(
          data: (results) =>
              results.any((value) => value != ConnectivityResult.none),
          orElse: () => false,
        );
    return _loading
        ? const Center(child: CircularProgressIndicator())
        : widget.paymentStep
        ? _buildPaymentStep(connected)
        : _buildSaleStep(connected);
  }

  Widget _buildSaleStep(bool connected) {
    final recentProducts = _recentProductIds
        .map(
          (id) => _products
              .where((product) => product['id']?.toString() == id)
              .firstOrNull,
        )
        .whereType<Map<String, dynamic>>()
        .toList();

    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 10, 16, 4),
          child: Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Sell',
                      style: Theme.of(context).textTheme.titleLarge?.copyWith(
                        fontWeight: FontWeight.w900,
                      ),
                    ),
                    Text(
                      '${_cashierName.isEmpty ? 'Attendant' : _cashierName} · ${businessDate(DateTime.now())}',
                      style: TextStyle(color: mutedOn(context), fontSize: 12),
                    ),
                  ],
                ),
              ),
              _connectionBadge(connected),
              const SizedBox(width: 4),
              IconButton(
                tooltip: 'Parked sales',
                onPressed: _openParked,
                icon: Badge(
                  isLabelVisible: _parked.isNotEmpty,
                  label: Text('${_parked.length}'),
                  child: const Icon(Icons.pause_circle_outline),
                ),
              ),
            ],
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 6, 14, 6),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _search,
                  textInputAction: TextInputAction.search,
                  onChanged: (_) {
                    _searchDebounce?.cancel();
                    _searchDebounce = Timer(
                      const Duration(milliseconds: 250),
                      () => _loadCatalog(showLoading: false),
                    );
                  },
                  onSubmitted: (_) {
                    _searchDebounce?.cancel();
                    _loadCatalog(showLoading: false);
                  },
                  decoration: InputDecoration(
                    hintText: 'Search products, SKU or barcode',
                    prefixIcon: const Icon(Icons.search),
                    suffixIcon: _search.text.isEmpty
                        ? null
                        : IconButton(
                            tooltip: 'Clear search',
                            onPressed: () {
                              _search.clear();
                              _loadCatalog(showLoading: false);
                            },
                            icon: const Icon(Icons.close),
                          ),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              SizedBox(
                height: 56,
                width: 56,
                child: IconButton.filledTonal(
                  tooltip: 'Scan barcode',
                  onPressed: _scanBarcode,
                  icon: const Icon(Icons.qr_code_scanner),
                ),
              ),
            ],
          ),
        ),
        if (_hasCachedProducts)
          const Padding(
            padding: EdgeInsets.fromLTRB(16, 0, 16, 6),
            child: Align(
              alignment: Alignment.centerLeft,
              child: Text(
                'Saved catalogue · stock may be out of date',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
              ),
            ),
          ),
        if (_offlineSales.isNotEmpty) _offlineSalesBanner(connected),
        if (_categories.isNotEmpty)
          SizedBox(
            height: 48,
            child: ListView(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 12),
              children: [
                Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 4),
                  child: ChoiceChip(
                    label: const Text('All'),
                    selected: _selectedCategory == null,
                    onSelected: (_) {
                      setState(() => _selectedCategory = null);
                      _loadCatalog(showLoading: false);
                    },
                  ),
                ),
                for (final category in _categories)
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 4),
                    child: ChoiceChip(
                      label: Text(category['name']?.toString() ?? 'Category'),
                      selected: _selectedCategory == category['id'],
                      onSelected: (_) {
                        setState(
                          () => _selectedCategory = category['id']?.toString(),
                        );
                        _loadCatalog(showLoading: false);
                      },
                    ),
                  ),
              ],
            ),
          ),
        Expanded(
          child: _loadError != null && _products.isEmpty
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.wifi_off_outlined, size: 36),
                        const SizedBox(height: 12),
                        Text(_loadError!, textAlign: TextAlign.center),
                        const SizedBox(height: 10),
                        OutlinedButton.icon(
                          onPressed: () => _loadCatalog(),
                          icon: const Icon(Icons.refresh),
                          label: const Text('Try again'),
                        ),
                      ],
                    ),
                  ),
                )
              : _products.isEmpty
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Text(
                      _search.text.isEmpty
                          ? 'No saved products yet.'
                          : 'No matches. Check the name, SKU or barcode.',
                      textAlign: TextAlign.center,
                    ),
                  ),
                )
              : RefreshIndicator(
                  onRefresh: () => _loadCatalog(showLoading: false),
                  child: ListView(
                    keyboardDismissBehavior:
                        ScrollViewKeyboardDismissBehavior.onDrag,
                    padding: const EdgeInsets.fromLTRB(14, 4, 14, 12),
                    children: [
                      if (_search.text.isEmpty &&
                          recentProducts.isNotEmpty) ...[
                        Padding(
                          padding: const EdgeInsets.fromLTRB(2, 4, 2, 8),
                          child: Text(
                            'Recently added',
                            style: Theme.of(context).textTheme.titleSmall
                                ?.copyWith(fontWeight: FontWeight.w800),
                          ),
                        ),
                        SizedBox(
                          height: 88,
                          child: ListView.separated(
                            scrollDirection: Axis.horizontal,
                            itemCount: recentProducts.length,
                            separatorBuilder: (_, _) =>
                                const SizedBox(width: 8),
                            itemBuilder: (context, index) {
                              final product = recentProducts[index];
                              return SizedBox(
                                width: 172,
                                child: Card(
                                  margin: EdgeInsets.zero,
                                  child: InkWell(
                                    borderRadius: BorderRadius.circular(18),
                                    onTap: () => _add(product),
                                    child: Padding(
                                      padding: const EdgeInsets.symmetric(
                                        horizontal: 12,
                                        vertical: 8,
                                      ),
                                      child: Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.start,
                                        mainAxisAlignment:
                                            MainAxisAlignment.center,
                                        children: [
                                          Text(
                                            product['name']?.toString() ??
                                                'Product',
                                            maxLines: 1,
                                            overflow: TextOverflow.ellipsis,
                                            style: const TextStyle(
                                              fontWeight: FontWeight.w700,
                                            ),
                                          ),
                                          const SizedBox(height: 4),
                                          Text(
                                            kes(
                                              numberValue(
                                                product['sellingPrice'],
                                              ),
                                            ),
                                            style: TextStyle(
                                              color: C.emerald,
                                              fontWeight: FontWeight.w800,
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                                  ),
                                ),
                              );
                            },
                          ),
                        ),
                        const SizedBox(height: 8),
                      ],
                      Padding(
                        padding: const EdgeInsets.fromLTRB(2, 4, 2, 8),
                        child: Text(
                          _search.text.isEmpty ? 'Products' : 'Search results',
                          style: Theme.of(context).textTheme.titleSmall
                              ?.copyWith(fontWeight: FontWeight.w800),
                        ),
                      ),
                      for (final product in _products)
                        _saleProductCard(product),
                    ],
                  ),
                ),
        ),
        _saleCheckoutBar(),
      ],
    );
  }

  Widget _saleProductCard(Map<String, dynamic> product) {
    final quantity = _available(product);
    final minimum = numberValue(product['minStock']);
    final outOfStock = quantity <= 0;
    final lowStock = !outOfStock && minimum > 0 && quantity <= minimum;
    final id = product['id']?.toString();
    final cartItem = id == null ? null : _cart[id];
    final cartQty = cartItem == null ? 0.0 : _qty(cartItem);
    final stockColor = outOfStock
        ? C.danger
        : lowStock
        ? C.warn
        : C.ok;
    final stockLabel = outOfStock
        ? 'Out of stock'
        : lowStock
        ? 'Low stock · $quantity ${product['unit'] ?? 'units'}'
        : '$quantity ${product['unit'] ?? 'units'} available';

    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: outOfStock && !_canOverride ? null : () => _add(product),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 10, 8, 10),
          child: Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      product['name']?.toString() ?? 'Product',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontSize: 15,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      kes(numberValue(product['sellingPrice'])),
                      style: const TextStyle(
                        fontSize: 15,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 3),
                    Row(
                      children: [
                        Icon(
                          outOfStock
                              ? Icons.cancel_outlined
                              : lowStock
                              ? Icons.warning_amber_rounded
                              : Icons.inventory_2_outlined,
                          size: 15,
                          color: stockColor,
                        ),
                        const SizedBox(width: 4),
                        Flexible(
                          child: Text(
                            stockLabel,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              color: stockColor,
                              fontSize: 12,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ),
                        if (cartQty > 0) ...[
                          const SizedBox(width: 8),
                          Text(
                            'In cart: ${_quantityLabel(cartQty)}',
                            style: TextStyle(
                              color: mutedOn(context),
                              fontSize: 12,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ],
                      ],
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              IconButton.filledTonal(
                tooltip: outOfStock && !_canOverride
                    ? 'Out of stock'
                    : cartQty > 0
                    ? 'Add one more'
                    : 'Add to sale',
                onPressed: outOfStock && !_canOverride
                    ? null
                    : () => _add(product),
                icon: const Icon(Icons.add),
              ),
            ],
          ),
        ),
      ),
    );
  }

  String _quantityLabel(double quantity) => quantity == quantity.roundToDouble()
      ? quantity.toInt().toString()
      : quantity.toString();

  Widget _saleCheckoutBar() => SafeArea(
    top: false,
    child: Container(
      padding: const EdgeInsets.fromLTRB(14, 8, 14, 8),
      decoration: BoxDecoration(
        color: Theme.of(context).colorScheme.surface,
        border: Border(top: BorderSide(color: C.border)),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          InkWell(
            borderRadius: BorderRadius.circular(14),
            onTap: _cart.isEmpty ? null : _openCartDetails,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 4),
              child: Row(
                children: [
                  const Icon(Icons.shopping_basket_outlined),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      _cart.isEmpty
                          ? 'Cart is empty · Add products to begin'
                          : '${_cart.length} ${_cart.length == 1 ? 'product' : 'products'} · Tap to review cart',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontWeight: FontWeight.w700),
                    ),
                  ),
                  Text(
                    kes(_total),
                    style: const TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.w900,
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              OutlinedButton.icon(
                onPressed: _cart.isEmpty ? null : _parkCart,
                icon: const Icon(Icons.pause),
                label: const Text('Hold sale'),
                style: OutlinedButton.styleFrom(minimumSize: const Size(0, 52)),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: FilledButton.icon(
                  onPressed: _cart.isEmpty ? null : _continueToPayment,
                  icon: const Icon(Icons.arrow_forward),
                  label: const Text('Continue to payment'),
                  style: FilledButton.styleFrom(
                    minimumSize: const Size.fromHeight(52),
                  ),
                ),
              ),
            ],
          ),
        ],
      ),
    ),
  );

  Future<void> _openCartDetails() async {
    if (_cart.isEmpty) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (sheetContext) => StatefulBuilder(
        builder: (sheetContext, setSheetState) => SizedBox(
          height: MediaQuery.sizeOf(sheetContext).height * .88,
          child: Column(
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(18, 0, 12, 8),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        'Current sale',
                        style: Theme.of(sheetContext).textTheme.titleLarge
                            ?.copyWith(fontWeight: FontWeight.w900),
                      ),
                    ),
                    TextButton.icon(
                      onPressed: () async {
                        await _clearCart();
                        if (sheetContext.mounted) setSheetState(() {});
                      },
                      icon: const Icon(Icons.delete_outline),
                      label: const Text('Clear'),
                      style: TextButton.styleFrom(
                        minimumSize: const Size(0, 48),
                      ),
                    ),
                  ],
                ),
              ),
              Expanded(
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
                  children: [
                    for (final item in _cart.values)
                      _cartItemCard(item, setSheetState),
                    const SizedBox(height: 8),
                    _discountEditor(setSheetState),
                    const SizedBox(height: 8),
                    _saleTotals(),
                    const SizedBox(height: 8),
                    OutlinedButton.icon(
                      onPressed: () async {
                        await _selectCustomer();
                        if (sheetContext.mounted) setSheetState(() {});
                      },
                      icon: const Icon(Icons.person_search_outlined),
                      label: Text(
                        _customerId == null
                            ? 'Walk-in customer · Change'
                            : '${_customers.where((row) => row['id']?.toString() == _customerId).firstOrNull?['name'] ?? 'Customer'} · Change',
                      ),
                      style: OutlinedButton.styleFrom(
                        minimumSize: const Size.fromHeight(52),
                      ),
                    ),
                  ],
                ),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
                child: FilledButton.icon(
                  onPressed: _cart.isEmpty
                      ? null
                      : () {
                          Navigator.pop(sheetContext);
                          _continueToPayment();
                        },
                  icon: const Icon(Icons.arrow_forward),
                  label: Text('Continue to payment · ${kes(_total)}'),
                  style: FilledButton.styleFrom(
                    minimumSize: const Size.fromHeight(54),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _cartItemCard(Map<String, dynamic> item, StateSetter setSheetState) {
    final quantity = _qty(item);
    final lineTotal = quantity * numberValue(item['sellingPrice']);
    final exceedsStock = quantity > _available(item);
    final priceOverridden = item['_unitPriceOverride'] != null;
    final regularPrice = numberValue(
      item['_baseSellingPrice'] ?? item['sellingPrice'],
    );
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 10, 6, 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        item['name']?.toString() ?? 'Product',
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(fontWeight: FontWeight.w800),
                      ),
                      const SizedBox(height: 3),
                      Text(
                        priceOverridden
                            ? 'Price changed · ${kes(regularPrice)} → ${kes(numberValue(item['sellingPrice']))} / ${item['_saleUnit'] ?? item['unit'] ?? 'unit'}'
                            : '${kes(numberValue(item['sellingPrice']))} / ${item['_saleUnit'] ?? item['unit'] ?? 'unit'}',
                        style: TextStyle(
                          color: priceOverridden ? C.warn : mutedOn(context),
                          fontSize: 12,
                          fontWeight: priceOverridden
                              ? FontWeight.w700
                              : FontWeight.normal,
                        ),
                      ),
                    ],
                  ),
                ),
                Text(
                  kes(lineTotal),
                  style: const TextStyle(fontWeight: FontWeight.w800),
                ),
                IconButton(
                  tooltip: 'Remove item',
                  onPressed: () async {
                    await _setQuantity(item, 0);
                    setSheetState(() {});
                  },
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            Row(
              children: [
                IconButton(
                  tooltip: 'Decrease quantity',
                  onPressed: () async {
                    await _setQuantity(item, quantity - 1);
                    setSheetState(() {});
                  },
                  icon: const Icon(Icons.remove_circle_outline),
                  constraints: const BoxConstraints(
                    minWidth: 48,
                    minHeight: 48,
                  ),
                ),
                SizedBox(
                  width: 64,
                  child: TextButton(
                    onPressed: () async {
                      await _editQuantity(item);
                      setSheetState(() {});
                    },
                    style: TextButton.styleFrom(
                      minimumSize: const Size(64, 48),
                    ),
                    child: Text(
                      _quantityLabel(quantity),
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Increase quantity',
                  onPressed: () async {
                    await _setQuantity(item, quantity + 1);
                    setSheetState(() {});
                  },
                  icon: const Icon(Icons.add_circle_outline),
                  constraints: const BoxConstraints(
                    minWidth: 48,
                    minHeight: 48,
                  ),
                ),
                Text(
                  '${item['_saleUnit'] ?? item['unit'] ?? 'unit'} · tap quantity to edit',
                  style: TextStyle(color: mutedOn(context), fontSize: 12),
                ),
              ],
            ),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                onPressed: () async {
                  await _editPrice(item);
                  setSheetState(() {});
                },
                icon: const Icon(Icons.edit_outlined),
                label: Text(
                  priceOverridden
                      ? 'Edit price · reason recorded'
                      : 'Edit price',
                ),
                style: TextButton.styleFrom(minimumSize: const Size(0, 48)),
              ),
            ),
            if (exceedsStock)
              Padding(
                padding: const EdgeInsets.only(left: 8, top: 2),
                child: Row(
                  children: [
                    const Icon(
                      Icons.warning_amber_rounded,
                      color: C.danger,
                      size: 17,
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        'Requested ${_quantityLabel(quantity)}; only ${_quantityLabel(_available(item))} available.',
                        style: const TextStyle(
                          color: C.danger,
                          fontWeight: FontWeight.w700,
                          fontSize: 12,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _discountEditor(StateSetter setSheetState) => Card(
    child: Padding(
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('Discount', style: TextStyle(fontWeight: FontWeight.w800)),
          const SizedBox(height: 8),
          Row(
            children: [
              SegmentedButton<bool>(
                showSelectedIcon: false,
                segments: const [
                  ButtonSegment(value: false, label: Text('KES')),
                  ButtonSegment(value: true, label: Text('%')),
                ],
                selected: {_discountPercent},
                onSelectionChanged: (value) {
                  setState(() => _discountPercent = value.first);
                  setSheetState(() {});
                  _persist();
                },
              ),
              const SizedBox(width: 10),
              Expanded(
                child: TextField(
                  controller: _discount,
                  textAlign: TextAlign.end,
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  decoration: InputDecoration(
                    hintText: '0',
                    prefixText: _discountPercent ? null : 'KES ',
                    suffixText: _discountPercent ? '%' : null,
                  ),
                  onChanged: (_) {
                    setState(() {});
                    setSheetState(() {});
                    _persist();
                  },
                ),
              ),
            ],
          ),
          if (_discountValue > 0) ...[
            const SizedBox(height: 10),
            TextField(
              controller: _discountReason,
              textCapitalization: TextCapitalization.sentences,
              maxLength: 200,
              decoration: InputDecoration(
                labelText:
                    'Discount reason · required above ${_discountReasonThresholdPercent.toStringAsFixed(0)}%',
                hintText: 'For example, damaged packaging',
              ),
              onChanged: (_) {
                setState(() {});
                setSheetState(() {});
                _persist();
              },
            ),
          ],
        ],
      ),
    ),
  );

  Widget _saleTotals() => Card(
    child: Padding(
      padding: const EdgeInsets.all(14),
      child: Column(
        children: [
          _moneyRow('Subtotal', _subtotal),
          _moneyRow('Discount', _discountValue),
          const Divider(height: 18),
          _moneyRow('Total', _total, bold: true),
        ],
      ),
    ),
  );

  Widget _connectionBadge(bool connected) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
    decoration: BoxDecoration(
      color: connected
          ? C.ok.withValues(alpha: .10)
          : C.warn.withValues(alpha: .15),
      borderRadius: BorderRadius.circular(20),
    ),
    child: Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Icon(
          connected ? Icons.cloud_done_outlined : Icons.cloud_off_outlined,
          size: 16,
          color: connected ? C.ok : C.warn,
        ),
        const SizedBox(width: 5),
        Text(
          connected ? 'Online' : 'Offline',
          style: TextStyle(
            color: connected ? C.ok : C.warn,
            fontSize: 12,
            fontWeight: FontWeight.w800,
          ),
        ),
      ],
    ),
  );

  Widget _offlineSalesBanner(bool connected) {
    final failed = _offlineSales.where((sale) => sale['status'] == 'failed');
    final failedCount = failed.length;
    final firstFailure = failedCount == 0 ? null : failed.first;
    final status = failedCount > 0
        ? '$failedCount sale${failedCount == 1 ? '' : 's'} need review · ${firstFailure?['lastError'] ?? 'Check stock and retry'}'
        : '${_offlineSales.length} offline sale${_offlineSales.length == 1 ? '' : 's'} waiting to sync';
    return Container(
      margin: const EdgeInsets.fromLTRB(14, 4, 14, 6),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      decoration: BoxDecoration(
        color: const Color(0xFFFFF0CC),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Row(
        children: [
          const Icon(Icons.cloud_upload_outlined, size: 18),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              status,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
            ),
          ),
          if (connected)
            IconButton(
              tooltip: failedCount > 0 ? 'Retry failed sales' : 'Sync sales',
              onPressed: () async {
                if (failedCount > 0) {
                  await ref.read(offlineSalesSyncProvider).retryFailed();
                } else {
                  await ref.read(offlineSalesSyncProvider).syncPending();
                }
                await _refreshOfflineSales();
              },
              icon: const Icon(Icons.sync),
            ),
        ],
      ),
    );
  }

  Widget _splitTenderEditor(int index) {
    final tender = _splitTenders[index];
    final tenderId = tender['id']?.toString() ?? 'legacy-$index';
    final method = tender['method']?.toString() ?? 'CASH';
    const methods = [
      ('CASH', 'Cash'),
      ('MPESA', 'M-Pesa'),
      ('BANK', 'Bank transfer'),
      ('CARD', 'Card'),
    ];
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Column(
        children: [
          Row(
            children: [
              Expanded(
                child: DropdownButtonFormField<String>(
                  key: ValueKey('split-$tenderId-$method'),
                  initialValue: method,
                  decoration: InputDecoration(
                    labelText: 'Payment ${index + 1}',
                  ),
                  items: [
                    for (final option in methods)
                      DropdownMenuItem(
                        value: option.$1,
                        child: Text(option.$2),
                      ),
                  ],
                  onChanged: (value) {
                    if (value == null) return;
                    setState(() {
                      _splitTenders[index] = {
                        ...tender,
                        'id': tenderId,
                        'method': value,
                      };
                    });
                    _persist();
                  },
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: TextFormField(
                  key: ValueKey('split-$tenderId-amount'),
                  initialValue: tender['amount']?.toString() ?? '',
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  decoration: const InputDecoration(labelText: 'Amount (KES)'),
                  onChanged: (value) {
                    _splitTenders[index]['amount'] = value;
                    setState(() {});
                    _persist();
                  },
                ),
              ),
              IconButton(
                tooltip: 'Remove payment',
                onPressed: () {
                  setState(() => _splitTenders.removeAt(index));
                  _persist();
                },
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          if (method == 'MPESA')
            TextFormField(
              key: ValueKey('split-$tenderId-mpesa'),
              initialValue: tender['mpesaReceiptNumber']?.toString() ?? '',
              textCapitalization: TextCapitalization.characters,
              inputFormatters: [
                FilteringTextInputFormatter.allow(RegExp(r'[A-Za-z0-9]')),
              ],
              decoration: const InputDecoration(
                labelText: 'M-Pesa confirmation code',
              ),
              onChanged: (value) {
                _splitTenders[index]['mpesaReceiptNumber'] = value;
                _persist();
              },
            ),
          if (method == 'BANK' || method == 'CARD')
            TextFormField(
              key: ValueKey('split-$tenderId-reference'),
              initialValue: tender['reference']?.toString() ?? '',
              textCapitalization: TextCapitalization.characters,
              decoration: InputDecoration(
                labelText:
                    '${method == 'BANK' ? 'Bank transfer' : 'Card'} reference',
              ),
              onChanged: (value) {
                _splitTenders[index]['reference'] = value;
                _persist();
              },
            ),
        ],
      ),
    );
  }

  Future<void> _selectPaymentMethod(String method, bool connected) async {
    if (!connected && method != 'CASH') return;
    setState(() {
      _method = method;
      if (_method == 'CASH' && _cashReceived.text.isEmpty) {
        _cashReceived.text = _total.toStringAsFixed(2);
      }
      if (_method == 'MPESA' && _mpesaAmount.text.isEmpty) {
        _mpesaAmount.text = _total.toStringAsFixed(2);
      }
      if (_method == 'SPLIT' && _splitTenders.isEmpty) {
        _splitTenders = [_newTender('CASH'), _newTender('MPESA')];
      }
    });
    await _persist();
  }

  Widget _paymentMethodSelector(bool connected) {
    const options = [
      ('CASH', 'Cash', Icons.payments_outlined),
      ('MPESA', 'M-Pesa', Icons.phone_android),
      ('CARD', 'Card', Icons.credit_card_outlined),
      ('BANK', 'Bank transfer', Icons.account_balance_outlined),
      ('CREDIT', 'Customer credit / deni', Icons.person_outline),
      ('SPLIT', 'Split payment', Icons.call_split),
    ];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          'Payment method',
          style: Theme.of(
            context,
          ).textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 8),
        LayoutBuilder(
          builder: (context, constraints) {
            final itemWidth = (constraints.maxWidth - 8) / 2;
            return Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final option in options)
                  SizedBox(
                    width: itemWidth,
                    height: 56,
                    child: _method == option.$1
                        ? FilledButton.icon(
                            onPressed: !connected && option.$1 != 'CASH'
                                ? null
                                : () => _selectPaymentMethod(
                                    option.$1,
                                    connected,
                                  ),
                            icon: Icon(option.$3),
                            label: Text(
                              option.$2,
                              maxLines: 2,
                              textAlign: TextAlign.center,
                            ),
                          )
                        : OutlinedButton.icon(
                            onPressed: !connected && option.$1 != 'CASH'
                                ? null
                                : () => _selectPaymentMethod(
                                    option.$1,
                                    connected,
                                  ),
                            icon: Icon(option.$3),
                            label: Text(
                              option.$2,
                              maxLines: 2,
                              textAlign: TextAlign.center,
                            ),
                          ),
                  ),
              ],
            );
          },
        ),
      ],
    );
  }

  Widget _buildPaymentStep(bool connected) {
    final customer = _customers
        .where((row) => row['id'] == _customerId)
        .firstOrNull;
    final balance = customer == null ? 0 : numberValue(customer['balance']);
    final limit = customer?['creditLimit'] == null
        ? null
        : numberValue(customer!['creditLimit']);
    final shortBy = switch (_method) {
      'CASH' => max(0, _total - _cashValue).toDouble(),
      'CREDIT' => _total,
      'SPLIT' => max(0, _total - _splitPaid).toDouble(),
      'MPESA' when _manualMpesa => max(
        0,
        _total - (double.tryParse(_mpesaAmount.text) ?? 0),
      ).toDouble(),
      _ => 0.0,
    };
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 28),
      children: [
        Row(
          children: [
            IconButton(
              onPressed: () => Navigator.of(context).maybePop(),
              icon: const Icon(Icons.arrow_back),
            ),
            Text(
              'Payment',
              style: Theme.of(
                context,
              ).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800),
            ),
          ],
        ),
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: Row(
            children: [
              const Icon(Icons.looks_two_outlined, color: C.emerald),
              const SizedBox(width: 8),
              Text(
                'Step 2 of 2 · Payment and confirmation',
                style: Theme.of(
                  context,
                ).textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w800),
              ),
            ],
          ),
        ),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: [
                for (final item in _cart.values)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: Text(item['name']?.toString() ?? 'Product'),
                    subtitle: Text(
                      '${_qty(item)} × ${kes(numberValue(item['sellingPrice']))}',
                    ),
                    trailing: Text(
                      kes(_qty(item) * numberValue(item['sellingPrice'])),
                    ),
                  ),
                const Divider(),
                _moneyRow('Subtotal', _subtotal),
                _moneyRow('Discount', _discountValue),
                const ListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text('Tax'),
                  trailing: Text('Not configured'),
                ),
                _moneyRow('Total', _total, bold: true),
              ],
            ),
          ),
        ),
        const SizedBox(height: 12),
        _paymentMethodSelector(connected),
        if (_paymentConfigError != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    'Could not load payment settings: $_paymentConfigError',
                    style: const TextStyle(color: C.warn),
                  ),
                ),
                IconButton(
                  tooltip: 'Retry payment settings',
                  onPressed: _loadCheckoutConfig,
                  icon: const Icon(Icons.refresh),
                ),
              ],
            ),
          ),
        const SizedBox(height: 12),
        if (_method == 'SPLIT') ...[
          Card(
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Split payment',
                    style: TextStyle(fontWeight: FontWeight.w800),
                  ),
                  const Text(
                    'Enter each confirmed payment. M-Pesa needs its confirmation code.',
                  ),
                  for (var index = 0; index < _splitTenders.length; index++)
                    _splitTenderEditor(index),
                  Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton.icon(
                      onPressed: () {
                        setState(() => _splitTenders.add(_newTender('CASH')));
                        _persist();
                      },
                      icon: const Icon(Icons.add),
                      label: const Text('Add payment method'),
                    ),
                  ),
                  _moneyRow('Amount received', _splitPaid, bold: true),
                  _moneyRow(shortBy > 0 ? 'Balance due' : 'Remaining', shortBy),
                  if (_splitPaid > _total)
                    const Text(
                      'Payment amounts exceed the sale total.',
                      style: TextStyle(color: C.danger),
                    ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 12),
        ],
        if (_method == 'CASH') ...[
          TextField(
            controller: _cashReceived,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: const InputDecoration(
              labelText: 'Amount received (KES)',
              prefixIcon: Icon(Icons.payments_outlined),
            ),
            onChanged: (_) {
              setState(() {});
              _persist();
            },
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              for (final amount in [_total, 500.0, 1000.0])
                ActionChip(
                  label: Text(amount == _total ? 'Exact' : kes(amount)),
                  onPressed: () {
                    _cashReceived.text = amount.toStringAsFixed(2);
                    setState(() {});
                    _persist();
                  },
                ),
            ],
          ),
          const SizedBox(height: 8),
          _moneyRow(
            shortBy > 0 ? 'Balance due' : 'Change due',
            shortBy > 0 ? shortBy : _change,
            bold: true,
          ),
        ],
        if (_method == 'MPESA') ...[
          const SizedBox(height: 8),
          SegmentedButton<bool>(
            segments: [
              ButtonSegment<bool>(
                value: false,
                label: Text(
                  _mpesaStkEnabled
                      ? 'STK Push'
                      : _mpesaMockEnabled
                      ? 'Demo payment'
                      : 'STK unavailable',
                ),
              ),
              const ButtonSegment<bool>(
                value: true,
                label: Text('Manual code'),
              ),
            ],
            selected: {_manualMpesa},
            onSelectionChanged: (selection) {
              if (!selection.first && !_mpesaStkEnabled && !_mpesaMockEnabled) {
                _message(
                  'STK Push is not configured. Enter a manual M-Pesa code instead.',
                );
                return;
              }
              setState(() {
                _manualMpesa = selection.first;
                if (_manualMpesa && _mpesaAmount.text.isEmpty) {
                  _mpesaAmount.text = _total.toStringAsFixed(2);
                }
                if (!_manualMpesa &&
                    _mpesaPhone.text.isEmpty &&
                    _customerId != null) {
                  _mpesaPhone.text =
                      _customers
                          .where((row) => row['id']?.toString() == _customerId)
                          .firstOrNull?['phone']
                          ?.toString() ??
                      '';
                }
              });
              _persist();
            },
          ),
          const SizedBox(height: 8),
          if (_manualMpesa) ...[
            TextField(
              controller: _mpesaReceipt,
              textCapitalization: TextCapitalization.characters,
              inputFormatters: [
                FilteringTextInputFormatter.allow(RegExp(r'[A-Za-z0-9]')),
              ],
              decoration: const InputDecoration(
                labelText: 'M-Pesa receipt number',
                hintText: 'For example, QAB123XYZ',
                prefixIcon: Icon(Icons.receipt_long_outlined),
              ),
              onChanged: (_) => _persist(),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: _mpesaAmount,
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              decoration: const InputDecoration(
                labelText: 'M-Pesa amount received (KES)',
                prefixIcon: Icon(Icons.payments_outlined),
              ),
              onChanged: (_) {
                setState(() {});
                _persist();
              },
            ),
            const ListTile(
              contentPadding: EdgeInsets.zero,
              leading: Icon(Icons.info_outline),
              title: Text('Record a payment already received'),
              subtitle: Text(
                'Enter the receipt from the customer’s confirmed M-Pesa transaction. This does not initiate STK Push.',
              ),
            ),
          ] else if (_mpesaStkEnabled) ...[
            TextField(
              controller: _mpesaPhone,
              keyboardType: TextInputType.phone,
              decoration: const InputDecoration(
                labelText: 'Customer phone number',
                hintText: '07… or 2547…',
                prefixIcon: Icon(Icons.phone_android),
              ),
              onChanged: (_) => _persist(),
            ),
            const Card(
              child: ListTile(
                leading: Icon(Icons.notifications_active_outlined),
                title: Text('Send M-Pesa request'),
                subtitle: Text(
                  'After you complete the sale, a request goes to this number. The customer enters their M-Pesa PIN on their phone.',
                ),
              ),
            ),
          ] else if (_mpesaMockEnabled)
            const Card(
              color: Color(0xFFE9F5ED),
              child: ListTile(
                leading: Icon(Icons.phone_android, color: C.emerald),
                title: Text('M-Pesa demo checkout'),
                subtitle: Text(
                  'Creates a pending mock payment and confirms it through the demo callback.',
                ),
              ),
            )
          else
            const Card(
              child: ListTile(
                leading: Icon(Icons.info_outline),
                title: Text('STK Push is not configured'),
                subtitle: Text(
                  'Use manual confirmation for an M-Pesa payment already received.',
                ),
              ),
            ),
        ],
        if (_method == 'BANK' || _method == 'CARD')
          TextField(
            controller: _paymentReference,
            textCapitalization: TextCapitalization.characters,
            decoration: InputDecoration(
              labelText:
                  '${_method == 'BANK' ? 'Bank transfer' : 'Card'} reference',
              prefixIcon: const Icon(Icons.receipt_long_outlined),
            ),
            onChanged: (_) => _persist(),
          ),
        if (_method == 'CREDIT' ||
            shortBy > 0 ||
            _method == 'MPESA' ||
            _method == 'SPLIT') ...[
          const SizedBox(height: 12),
          OutlinedButton.icon(
            onPressed: connected ? _selectCustomer : null,
            icon: const Icon(Icons.person_search_outlined),
            label: Text(
              customer == null
                  ? 'Select customer for the balance'
                  : '${customer['name']} · due ${kes(balance)}',
            ),
          ),
          if (customer != null)
            Card(
              child: ListTile(
                title: Text(customer['name']?.toString() ?? 'Customer'),
                subtitle: Text(
                  'Outstanding ${kes(balance)} · Credit limit ${limit == null ? 'not set' : kes(limit)}',
                ),
              ),
            ),
        ],
        if (!connected)
          Card(
            color: Color(0xFFFFF0CC),
            child: ListTile(
              leading: const Icon(Icons.cloud_off_outlined),
              title: const Text('Offline cash sale'),
              subtitle: const Text(
                'Cash paid in full can be saved on this device and synced when you reconnect. Other payment methods need a connection.',
              ),
              trailing: _method == 'CASH'
                  ? null
                  : TextButton(
                      onPressed: () {
                        setState(() {
                          _method = 'CASH';
                          _cashReceived.text = _total.toStringAsFixed(2);
                        });
                        _persist();
                      },
                      child: const Text('Use cash'),
                    ),
            ),
          ),
        if (_hasCachedProducts)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 8),
            child: Text(
              'Cached product stock can be out of date. The API will validate availability when online.',
            ),
          ),
        const SizedBox(height: 16),
        FilledButton.icon(
          onPressed: _saving || (!connected && _method != 'CASH')
              ? null
              : _checkout,
          icon: _saving
              ? const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(
                    strokeWidth: 2,
                    color: Colors.white,
                  ),
                )
              : const Icon(Icons.check_circle_outline),
          label: Text(
            _saving
                ? 'Saving sale…'
                : connected
                ? 'Complete Sale · ${kes(_total)}'
                : 'Save cash sale offline · ${kes(_total)}',
          ),
        ),
        if (_loadError != null)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Text(
              'Catalog refresh failed: $_loadError',
              style: const TextStyle(color: C.danger),
            ),
          ),
      ],
    );
  }

  Widget _moneyRow(String title, double value, {bool bold = false}) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Row(
      children: [
        Expanded(
          child: Text(
            title,
            style: TextStyle(
              fontWeight: bold ? FontWeight.w800 : FontWeight.normal,
            ),
          ),
        ),
        Text(
          kes(value),
          style: TextStyle(
            fontWeight: bold ? FontWeight.w800 : FontWeight.normal,
            fontSize: bold ? 18 : 14,
          ),
        ),
      ],
    ),
  );
}
