import unittest
from datetime import datetime
from unittest.mock import patch

import app as app_module
from app import calculate_account_summary, invoice_period_for, parse_viviendas


class BillingCalculationTests(unittest.TestCase):
    def test_monthly_total_multiplies_tariff_by_houses(self):
        summary = calculate_account_summary(15000, 'Mensual', ['Casa 1', 'Casa 2', 'Casa 3'], [])

        self.assertEqual(summary['valor_por_vivienda'], 15000)
        self.assertEqual(summary['total'], 45000)

    def test_quincenal_total_includes_recurring_charges(self):
        charges = [{'valor': 2000}, {'valor': 1000}]
        summary = calculate_account_summary(15000, 'Quincenal', ['Casa 1', 'Casa 2'], charges)

        self.assertEqual(summary['valor_por_vivienda'], 7500)
        self.assertEqual(summary['valor_cargos'], 3000)
        self.assertEqual(summary['total'], 18000)

    def test_missing_houses_are_not_charged_for_base_tariff(self):
        summary = calculate_account_summary(15000, 'Mensual', [], [])

        self.assertEqual(summary['cantidad_viviendas'], 0)
        self.assertEqual(summary['total'], 0)

    def test_monthly_tariff_must_be_even_for_exact_quincenal_amount(self):
        with self.assertRaises(ValueError):
            calculate_account_summary(15001, 'Quincenal', ['Casa 1'], [])

    def test_quincenal_period_is_split_into_first_and_second_half(self):
        self.assertEqual(invoice_period_for('Quincenal', datetime(2026, 12, 15)), '2026-12-Q1')
        self.assertEqual(invoice_period_for('Quincenal', datetime(2026, 12, 16)), '2026-12-Q2')
        self.assertEqual(invoice_period_for('Mensual', datetime(2026, 12, 16)), '2026-12')


class ViviendaValidationTests(unittest.TestCase):
    def test_parse_viviendas_trims_and_ignores_blank_lines(self):
        self.assertEqual(parse_viviendas([' Casa principal ', '', 'Lote 2'], required=True),
                         ['Casa principal', 'Lote 2'])

    def test_parse_viviendas_rejects_duplicate_names(self):
        with self.assertRaises(ValueError):
            parse_viviendas(['Casa principal', ' casa principal '])

    def test_new_associate_requires_at_least_one_vivienda(self):
        with self.assertRaises(ValueError):
            parse_viviendas(['', '  '], required=True)


class BillingAccountRouteTests(unittest.TestCase):
    def test_associate_sees_house_details_and_monthly_total(self):
        demo_associate = {
            'id': 42,
            'nombre': 'Ana Torres',
            'documento': '123456789',
            'telefono': '',
            'vereda': '',
            'estado': 'Activo',
            'frecuencia_pago': 'Mensual',
            'viviendas': ['Casa 1', 'Casa 2', 'Casa 3'],
        }
        app_module.app.config['TESTING'] = True
        with patch('app.get_db_or_fallback', return_value=None), \
                patch('app.DEMO_USUARIOS', [demo_associate]):
            with app_module.app.test_client() as client:
                with client.session_transaction() as session:
                    session['usuario'] = demo_associate['nombre']
                    session['rol'] = 'usuario'
                    session['documento'] = demo_associate['documento']
                response = client.get('/mi-cuenta')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Casa 3', response.data)
        self.assertIn(b'45.000', response.data)

    def test_account_details_do_not_cross_organization_boundaries(self):
        demo_associate = {
            'id': 42,
            'nombre': 'Ana Torres',
            'documento': '123456789',
            'telefono': '',
            'vereda': '',
            'estado': 'Activo',
            'frecuencia_pago': 'Mensual',
            'viviendas': ['Casa privada'],
            'organizacion_id': 2,
        }
        app_module.app.config['TESTING'] = True
        with patch('app.get_db_or_fallback', return_value=None), \
                patch('app.DEMO_USUARIOS', [demo_associate]):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = demo_associate['nombre']
                    user_session['rol'] = 'usuario'
                    user_session['documento'] = demo_associate['documento']
                    user_session['organizacion_id'] = 1
                response = client.get('/mi-cuenta')

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'Casa privada', response.data)


class BillingInvoiceGenerationTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_generate_invoices_for_active_accounts_once_per_period(self):
        associates = [
            {
                'id': 42,
                'nombre': 'Ana Torres',
                'documento': '123',
                'telefono': '',
                'vereda': 'El Roble',
                'estado': 'Activo',
                'frecuencia_pago': 'Mensual',
                'viviendas': ['Casa 1', 'Casa 2'],
            },
            {
                'id': 43,
                'nombre': 'Luis Gómez',
                'documento': '456',
                'telefono': '',
                'vereda': 'La Loma',
                'estado': 'Suspendido',
                'frecuencia_pago': 'Mensual',
                'viviendas': ['Casa 1'],
            },
        ]
        invoices = []
        with patch('app.DEMO_USUARIOS', associates), \
                patch('app.DEMO_FACTURAS', invoices), \
                patch('app.DEMO_TARIFF_MONTHLY', 15000), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                first = client.post('/facturacion', data={'action': 'generate_invoices'})
                second = client.post('/facturacion', data={'action': 'generate_invoices'})

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]['documento'], '123')
        self.assertEqual(invoices[0]['valor'], 30000)
        self.assertEqual(invoices[0]['estado'], 'Pendiente')


class PaymentReceiptTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True

    def test_manual_payment_records_method_and_owner_can_print_receipt(self):
        invoices = [{
            'id': 52,
            'numero': 'F-202612-42',
            'asociado': 'Ana Torres',
            'documento': '123',
            'fecha': '2026-12-01',
            'periodo': '2026-12',
            'valor': 30000,
            'estado': 'Pendiente',
            'fecha_pago': None,
            'metodo': None,
        }]
        with patch('app.DEMO_FACTURAS', invoices), \
                patch('app.get_db_or_fallback', return_value=None), \
                patch('app.get_db', return_value=None):
            with app_module.app.test_client() as client:
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Admin'
                    user_session['rol'] = 'administrador'
                payment_response = client.post('/facturacion', data={
                    'action': 'pay_invoice',
                    'id_factura': '52',
                    'metodo': 'Transferencia',
                })
                with client.session_transaction() as user_session:
                    user_session['usuario'] = 'Ana Torres'
                    user_session['documento'] = '123'
                    user_session['rol'] = 'usuario'
                receipt_response = client.get('/mis-facturas/F-202612-42/comprobante')

        self.assertEqual(payment_response.status_code, 302)
        self.assertEqual(invoices[0]['estado'], 'Pagada')
        self.assertEqual(invoices[0]['metodo'], 'Transferencia')
        self.assertEqual(receipt_response.status_code, 200)
        self.assertIn(b'Comprobante de pago', receipt_response.data)
        self.assertIn(b'Transferencia', receipt_response.data)


if __name__ == '__main__':
    unittest.main()
