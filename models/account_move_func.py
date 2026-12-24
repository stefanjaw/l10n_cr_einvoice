from odoo import models, fields, api, exceptions
from odoo.exceptions import ValidationError
from datetime import datetime,timezone, timedelta

from lxml.etree import Element, fromstring, parse, tostring, XMLParser

from odoo.tools.translate import _
from .xslt import __path__ as path
import lxml.etree as ET
import pytz
import json
import re
import requests
import base64
import xmltodict
import logging
import time


from .electronic_doc import ElectronicDoc as ED

log = _logger = _logging = logging.getLogger(__name__)

TYPE2REFUND = {
    'out_invoice': 'out_refund',        # Customer Invoice
    'in_invoice': 'in_refund',          # Vendor Bill
    'out_refund': 'out_invoice',        # Customer Credit Note
    'in_refund': 'in_invoice',          # Vendor Credit Note
}

class AccountMoveFunctions(models.Model):
    _inherit = "account.move"

    @api.onchange('partner_id')
    def fe_partner_activity_code_id_reset(self):
        for record in self:
            record.fe_partner_activity_code_id = None
    
    @api.constrains('fe_doc_ref')
    def _constrains_fe_doc_ref(self):
        _logger.info(f"===== _constrains_fe_doc_ref para nota credito o nota debito")
        if self.name:
            if self.name[8:10] == '03' or self.name[8:10] == '02':
                doc = self.search([('name', '=', self.fe_doc_ref)])
                if not doc:
                    msg = f"El documento de referencia no existe: {self.fe_doc_ref}"
                # raise ValidationError( msg )
                
    def _rate(self,date):
        _logger.info(f"DEF101 =====")
        rate_obj = self.env['res.currency.rate'].search([('name','=',date),('company_id','=',self.company_id.id)])
        if rate_obj:
            rate_calculation = 1 / rate_obj.rate
            rate_name =  datetime.strptime(rate_obj.name,"%Y-%m-%d")
            self.fe_currency_rate = "Fecha : %s || Cambio: %s" % (rate_name.strftime("%d/%m/%Y"), round(rate_calculation , 2) )
            return
        else:
            update_currency = getattr(self.company_id, "_update_currency_bccr", None)
            if callable(update_currency):
                success = self.company_id._update_currency_bccr(date)
                if success:
                    return self._rate(date)
                else:
                    self.fe_currency_rate = "Se produjo un error"
                    return
            else:
                self.fe_currency_rate = "No existe el tipo de cambio"
                return 
    
    @api.depends('company_id')
    def _get_country_code(self):
        log.info('--> 1575319718 _get_country_code ')
        for s in self:
            s.fe_current_country_company_code = s.company_id.country_id.code


    
    def _compute_exoneraciones(self):
                _logger.info(f"DEF132 ===== _compute_exoneraciones")
                for record in self:
                  record.TotalServExonerado = 0
                  record.TotalMercExonerada = 0
                  record.TotalExonerado = 0

                  if record.fiscal_position_id:
                      for i in record.invoice_line_ids:
                            if not i.tax_ids:
                                continue
                            fiscal = record.fiscal_position_id.tax_ids.search([('tax_dest_id','=',i.tax_ids[0].id)])
                            old_tax = record.fiscal_position_id.tax_ids.search([('tax_dest_id','=',i.tax_ids[0].id)]).tax_src_id
                            LineaImpuestoTarifa = round(old_tax.amount,2)
                            percent = fiscal.tax_src_id.amount - fiscal.tax_dest_id.amount
                            if i.product_id.type == 'service':
                                record.TotalServExonerado =   \
                                    record.TotalServExonerado + i.price_subtotal * ( percent / LineaImpuestoTarifa )
                            else:
                                record.TotalMercExonerada = record.TotalMercExonerada + i.price_subtotal * ( percent / LineaImpuestoTarifa )

                      record.TotalExonerado = record.TotalServExonerado + record.TotalMercExonerada
    
    def _compute_gravados_exentos(self):
        _logger.info(f"DEF92 ===== _compute_gravados_exentos: {self}")
        for record in self:
            fiscal_position_id = record.fiscal_position_id
            _logger.info(f"DEF98 fiscal_position_id: {fiscal_position_id.id}- {fiscal_position_id.name}\n")
            for i in record.invoice_line_ids:
                if not i.tax_ids:
                    continue
                _logger.info(f"DEF96 invoice_line description: {i.name}\n")
                fiscal = record.fiscal_position_id.tax_ids.search([('tax_dest_id','=',i.tax_ids[0].id)]) 
                
                old_tax = record.fiscal_position_id.tax_ids.search([('tax_dest_id','=',i.tax_ids[0].id)]).tax_src_id        
                LineaImpuestoTarifa = round(old_tax.amount,2)
                _logger.info(f"DEF101 invoice_line LineaImpuestoTarifa: {LineaImpuestoTarifa}\n")
                percent = fiscal.tax_src_id.amount - fiscal.tax_dest_id.amount
                LineaMontoTotal = round((i.quantity * i.price_unit),5)
                if i.product_id.type == 'service':
                            #asking for tax for know if the product is Tax Free
                            if i.tax_ids:
                                if record.fiscal_position_id:
                                    record.fe_total_servicio_gravados = record.fe_total_servicio_gravados + (1-percent/LineaImpuestoTarifa) * LineaMontoTotal
                                else:
                                    record.fe_total_servicio_gravados = record.fe_total_servicio_gravados + LineaMontoTotal
                            else:
                                record.fe_total_servicio_exentos = record.fe_total_servicio_exentos + LineaMontoTotal
                else:
                            if i.tax_ids:
                                if record.fiscal_position_id:
                                    record.fe_total_mercancias_gravadas = record.fe_total_mercancias_gravadas + (1-percent/LineaImpuestoTarifa) * LineaMontoTotal
                                else:
                                    record.fe_total_mercancias_gravadas = record.fe_total_mercancias_gravadas + LineaMontoTotal #LineaSubTotal
                            else:
                                record.fe_total_mercancias_exentas = record.fe_total_mercancias_exentas + LineaMontoTotal #LineaSubTotal

            record.fe_total_gravado = record.fe_total_servicio_gravados + record.fe_total_mercancias_gravadas
            record.fe_total_exento = record.fe_total_mercancias_exentas + record.fe_total_servicio_exentos


            _logger.info(f"record.fe_total_servicio_gravados: {record.fe_total_servicio_gravados}")
            _logger.info(f"record.fe_total_servicio_exentos: {record.fe_total_servicio_exentos}")
            _logger.info(f"record.fe_total_mercancias_gravadas: {record.fe_total_servicio_gravados}")
            _logger.info(f"record.fe_total_mercancias_exentas: {record.fe_total_servicio_exentos}")
            _logger.info(f"record.fe_total_gravado: {record.fe_total_gravado}")
            _logger.info(f"record.fe_total_exento: {record.fe_total_exento}")
            
            STOP122

    def _compute_total_descuento(self):
        _logger.info(f"DEF185 ===== _compute_total_descuento")
        log.info('--> factelec/_compute_total_descuento')
        for s in self:
            totalDiscount = 0
            for i in s.invoice_line_ids:
                if i.discount:
                    discount = i.price_unit * (i.discount/100)
                    totalDiscount = totalDiscount + discount
        self.fe_total_descuento = totalDiscount


    def _compute_total_venta(self):
        _logger.info(f"DEF197 ===== _compute_total_venta")
        log.info('--> factelec/_compute_total_venta')
        for s in self:
            totalSale = 0
            for i in s.invoice_line_ids:
                totalAmount = i.price_unit * i.quantity
                totalSale = totalSale + totalAmount

        self.fe_total_venta = totalSale


    @api.depends("fe_total_mercancias_exentas")
    def _compute_total_mercancias_exentas(self):
        _logger.info(f"DEF210 ===== fe_total_mercancias_exentas")
        log.info('--> factelec/_compute_total_mercancias_exentas REPETIDO2')
        total_mercancias_exentas = 0
        for s in self:
            for i in s.invoice_line_ids:
                if i.product_id.type != 'Service':
                    #asking for tax for know if the product is exempt
                    if not i.tax_ids:
                        totalAmount = i.price_unit * i.quantity
                        total_mercancias_exentas = total_mercancias_exentas + totalAmount

        self.fe_total_mercancias_exentas = total_mercancias_exentas

    def _remove_sign(self,xml):
        _logger.info(f"DEF224 =====")
        log.info('--> factelec/_remove_sign')
        ds = "http://www.w3.org/2000/09/xmldsig#"
        xades = "http://uri.etsi.org/01903/v1.3.2#"

        root_xml = fromstring(base64.b64decode(xml))
        ns2 = {"ds": ds, "xades": xades}
        signature = root_xml.xpath("//ds:Signature", namespaces=ns2)[0]
        root_xml.remove(signature)
        return root_xml

    # def convert_xml_to_dic(self, xml):
    #     _logger.info(f"DEF200 =====")
    #     STOP201
    #     log.info('--> factelec-Invoice-convert_xml_to_dic')
    #     dic = xmltodict.parse(base64.b64decode(xml))
    #     return dic

    def get_doc_type(self, dic):
        _logger.info(f"DEF242 =====")
        log.info('--> factelec/get_doc_type')
        tag_TE = 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.3/tiqueteElectronico'
        tag_FE = 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.3/facturaElectronica'
        tag_MH = 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.3/mensajeHacienda'
        try:
            if 'TiqueteElectronico' in dic.keys():
                if dic['TiqueteElectronico']['@xmlns'] == tag_TE:
                    return 'TE'
            elif 'FacturaElectronica' in dic.keys():
                if dic['FacturaElectronica']['@xmlns'] == tag_FE:
                    return 'FE'
            elif 'MensajeHacienda' in dic.keys():
                if dic['MensajeHacienda']['@xmlns'] == tag_MH:
                    return 'MH'
        except Exception as e:
            log.info('\n "error al obtener tipo de archivo xml %s"\n', e)
            return False

    @api.onchange("fe_xml_supplier_hacienda")
    def _onchange_xml_hacienda(self):
       _logger.info(f"DEF263 =====")
       #1569524732
       if self.fe_xml_supplier_hacienda:
           root_xml = self._remove_sign(self.fe_xml_supplier_hacienda)
           dic = self.convert_xml_to_other(self.fe_xml_supplier_hacienda, type_dest="dict")
           if not dic.get("MensajeHacienda"):
               raise exceptions.UserError(("El xml de hacienda no es un archivo valido"))

    @api.onchange("fe_xml_supplier")
    def _onchange_xml_factura(self):
        _logger.info(f"DEF273 =====")
        #1569524296
        log.info('--> factelec/_onchange_field')
        if self.fe_xml_supplier:
            root_xml = self._remove_sign(self.fe_xml_supplier)
            dic = self.convert_xml_to_other(self.fe_xml_supplier, type_dest="dict")
            if not dic.get("FacturaElectronica"):
                raise exceptions.UserError(("La factura xml no es un archivo de factura valido"))
            doc_type = self.get_doc_type(dic)
            # 1570054332
            self.fe_xml_supplier_xslt = self.transform_doc(root_xml,doc_type)
            self.update({'fe_clave' : dic['FacturaElectronica']['Clave']})
        else:
            return{
                'value': {
                            'fe_xml_supplier_xslt': None,
                            'fe_msg_type': None,
                            'fe_detail_msg':None,
                            'fe_clave':None,
                        }
            }


    def _cr_validate_mensaje_receptor(self):
        _logger.info(f"DEF297 =====")
        log.info('--> factelec-Invoice-_cr_validate_mensaje_receptor')
        #if self.state != 'open':  #Se cambio de 'open' a draft or cancel
        #if (self.state != 'open' and self.state != 'paid'):
        #   msg = 'La factura debe de estar en Open o Paid para poder confirmarse'
        #   raise exceptions.UserError((msg))
        if self.fe_msg_type == False:
            msg = 'Falta seleccionar el mensaje: Acepta, Acepta Parcial o Rechaza el documento'
            raise exceptions.UserError((msg))
        else:
            if self.fe_detail_msg == False and  self.fe_msg_type != '1':
                msg = 'Falta el detalle mensaje'
                raise exceptions.UserError((msg))


        log.info('===> XXXX VALIDACION QUE HAY ADJUNTO UN XML DEL EMISOR/PROVEEDOR')
        log.info('===> XXXX VALIDACION QUE EL XML ES DEL TIPO FacturaElectronica')


    def _cr_xml_mensaje_receptor(self):
        _logger.info(f"DEF317 =====")
        log.info('--> factelec-Invoice-_cr_xml_mensaje_receptor')

        bill_dic = self.convert_xml_to_other(self.fe_xml_supplier, type_dest="dict")

        if 'FacturaElectronica' in bill_dic.keys():

            self.invoice = {self.fe_doc_type:{
                'Clave':bill_dic['FacturaElectronica']['Clave'],
                'NumeroCedulaEmisor':bill_dic['FacturaElectronica']['Emisor']['Identificacion']['Numero'],
                'TipoCedulaEmisor':bill_dic['FacturaElectronica']['Emisor']['Identificacion']['Tipo'],
                'FechaEmisionDoc':self.fe_fecha_emision_doc.split(' ')[0]+'T'+self.fe_fecha_emision_doc.split(' ')[1]+'-06:00',
                'Mensaje':self.fe_msg_type,
                'DetalleMensaje':self.fe_detail_msg,
                'CodigoActividad': self.fe_activity_code_id.code,
                'CondicionImpuesto':self.tax_condition,
                #PENDIENTE AGREGAR CAMPO 'MontoTotalImpuestoAcreditar':'PENDIENTE2 CALCULAR 0.00',
                #PENDIENTE AGREGAR CAMPO 'MontoTotalDeGastoAplicable':'PENDIENTE2 CALCULAR 0.00',
                'MontoTotalImpuesto':bill_dic['FacturaElectronica']['ResumenFactura']['TotalImpuesto'],
                'TotalFactura':bill_dic['FacturaElectronica']['ResumenFactura']['TotalComprobante'],
                'NumeroCedulaReceptor':self.company_id.vat.replace('-','').replace(' ','') or None,#bill_dic['FacturaElectronica']['Receptor']['Identificacion']['Numero'],
                'TipoCedulaReceptor':bill_dic['FacturaElectronica']['Receptor']['Identificacion']['Tipo'],
                'NumeroConsecutivoReceptor':self.name,
                #'EmisorEmail':self.partner_id.email,
                #'pdf':self._get_pdf_bill(self.id) or None,
                }}
            return self.invoice
        else:
            msg = 'adjunte una factura electronica antes de confirmar la aceptacion'
            raise exceptions.UserError((msg))

    def _cr_post_server_side(self):
        _logger.info(f"    ===== _cr_post_server_side self: {self}")
        if not self.company_id.fe_certificate:
            raise exceptions.UserError(('No se encuentra el certificado en compañia'))
            
        log.info('--> factelec-Invoice-_cr_post_server_side')
        
        if self.name[8:10] == '05':
            self._cr_validate_mensaje_receptor()
            invoice = self._cr_xml_mensaje_receptor()
        else:
            invoice = self._cr_xml_factura_electronica()
        
        json_string = {
                      'invoice': invoice,
                      'certificate':base64.b64encode(self.company_id.fe_certificate).decode('utf-8'),
                      'token_user_name':self.company_id.fe_user_name,
                      }
        json_to_send = json.dumps(json_string)
        # _logger.info(f"    ==== json to send : \n {json_to_send[:2500]} \n")
        
        test_json = json.dumps(json_string, indent=4)
        _logger.info(f"    ==== json to send test_json : \n {test_json[:10000]} \n")
        
        header = {'Content-Type':'application/json'}
        url = self.company_id.fe_url_server
        # raise ValidationError("STOP333")
        try:
            response = requests.post(url, headers = header, data = json_to_send)
        except Exception as ex:
            if 'Name or service not known' in str(ex.args):
                raise ValidationError('Error al conectarse con el servidor! valide que sea un URL valido ya que el servidor no responde')
            else:
                 raise ValidationError(ex) 
        try:
           json_response = json.loads(response.text)
           
           result = ""
           if "result" in json_response.keys():
               result = json_response['result']
               if "status" in result.keys():
                   if result['status'] == "200":
                       log.info('====== Exito \n')
                       self.update({'fe_server_state':'enviado a procesar'})

               elif "error" in  result.keys():
                    if self.name in str(result) and 'already exists' in str(result):
                        _logging.info(f"DEF349 {self.name} - Already Processed or Duplicated\n")
                        self.update({'fe_server_state':'enviado a procesar'})
                    else:
                        result = json_response['result']['error']
                        _logging.info(f"DEF353 {self.name} Error: {result}\n")
                        body = "Error "+result
                        self.write_chatter(body)
                        raise ValidationError( body )
        except Exception as e:
            body = "Error "+str(e)
            self.write_chatter(body)


    def confirm_bill(self):
        log.info(f"--> factelec-Invoice-confirm_bill self: {self}")

        if not 'http://' in self.company_id.fe_url_server and  not 'https://' in self.company_id.fe_url_server:
            raise ValidationError("El campo Server URL en comapañia no tiene el formato correcto, asegurese que contenga http://")

        if self.state == 'draft':
           raise exceptions.UserError('VALIDE primero este documento')

        elif not self.fe_payment_type:
           raise exceptions.UserError('Seleccione el TIPO de PAGO')

        if self.fe_xml_hacienda:
           raise exceptions.UserError("Ya se tiene la RESPUESTA de Hacienda")

        country_code = self.company_id.partner_id.country_id.code

        self.source_date = self.invoice_date

        if country_code == 'CR':
            tz = pytz.timezone('America/Costa_Rica')
            
            if self.name[8:10] == "01": 
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                   #FACTURA ELECTRONICA
                self.fe_doc_type = "FacturaElectronica"
                self._cr_post_server_side()
                

            elif self.name[8:10] == "02":
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                  #NOTA DEBITO ELECTRONICA
                self.fe_doc_type = "NotaDebitoElectronica"
                self._cr_post_server_side()

            elif self.name[8:10] == "03": 
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                 #NOTA CREDITO ELECTRONICA
                self.fe_doc_type = "NotaCreditoElectronica"
                self._cr_post_server_side()
            
            elif self.name[8:10] == "04": 
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                 #NOTA TIQUETE ELECTRONICO
                self.fe_doc_type = "TiqueteElectronico"
                self._cr_post_server_side()

            elif self.name[8:10] == "05":                 #Vendor Bill - Mensaje Receptor - Aceptar Factura

                if self.fe_xml_hacienda:
                   msg = '--> Ya se tiene el XML de Hacienda Almacenado'
                   log.info(msg)
                   raise exceptions.UserError((msg))

                else:
                   self.fe_doc_type = "MensajeReceptor"
                   self.fe_fecha_emision_doc = datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S")
                   self._cr_post_server_side()

            elif self.name[8:10] == "08":  
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                  #FACTURA ELECTRONICA COMPRA
                self.fe_doc_type = "FacturaElectronicaCompra"
                self._cr_post_server_side()

            elif self.name[8:10] == "09":
                self._validate_company()
                # self.validar_datos_factura()
                self._validate_invoice_line()                    #FACTURA ELECTRONICA EXPORTACION
                self.fe_doc_type = "FacturaElectronicaExportacion"
                self._cr_post_server_side()
            elif self.name[8:10] == "10":
                # self._validate_company()
                # self.validar_datos_factura()
                # self._validate_invoice_line()                    #FACTURA ELECTRONICA COMPRA
                # self.fe_doc_type = "ReciboElectronicoPago"
                # self.fe_fecha_emision = datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S")
                _logger.info(f"DEF453 self.fe_fecha_emision: {self.fe_fecha_emision}")
                if self.fe_clave in [False, ""]:
                    self._generar_clave()
                    _logger.info(f"DEF456 self.fe_clave: {self.fe_clave}")
                self._cr_post_server_side()
            else:
                msg1 = f"Unkown Document Type: {self.fe_doc_type}"
                raise ValidationError( msg1 )

    def transform_doc(self,root_xml,type):
        _logger.info(f"DEF475 =====")
        log.info('--> transform_doc')
        transform = None
        dom = ET.fromstring(tostring(root_xml,pretty_print=True))
        
        #filedir = os.path.dirname(os.path.realpath(__file__))
        #filepath = os.path.join(filedir, 'xslt/fe.xslt')
        ruta = path._path[0]+"/fe.xslt"
        if(type == 'FE'):
            transform = ET.XSLT(ET.parse(ruta))
        nuevodom = transform(dom)
        return ET.tostring(nuevodom, pretty_print=True)


    def _get_date(self, date):
       _logger.info(f"DEF490 =====")
       log.info('--> factelec/Invoice/_get_date')
       date_obj = datetime.strptime(date, "%Y-%m-%d")

       tm = pytz.timezone(self.env.user.tz or 'America/Costa_Rica')
       now_timezone  =  pytz.utc.localize(date_obj).astimezone(tm)
       date = now_timezone
       return date.strftime("%y-%m-%d").split('-')


    def _transform_date(self,date,tz):
        _logger.info(f"DEF501 =====")
        log.info('--> factelec-Invoice-_transform_date')
        new_date = ''
        if tz == "GMT":
             date_obj = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
             tm = pytz.timezone(self.env.user.tz or 'America/Costa_Rica')
             now_timezone  =  pytz.utc.localize(date_obj).astimezone(tm)
             new_date = now_timezone.isoformat('T')
        if tz == "UTC":
             new_date = datetime.strptime(date,"%Y-%m-%d %H:%M:%S").isoformat('T')+"Z"
        return new_date

    def _validate_company(self):
        _logger.info(f"    ===== _validate_company self: {self.name}")
        error = False
        msg = 'En Compania:\n'
        if not self.company_id.country_id:
            error = True
            msg += "El pais de la compañia es requerido.\n"

        if not self.company_id.fe_url_server:
            error = True
            msg += "Configure el URL del Servidor en Settings/User & Companies/ TAB: Factura Electronica -> URL\n"
        if not self.company_id.fe_activity_code_ids:
            error = True
            msg += "Falta agregar codigo de actividad en Settings/User & Companies/TAB: Factura Electronica\n"
        if error:
            raise exceptions.UserError((msg))

    def _validate_invoice_line(self):
        if len( self.name ) != 20:
            return
        _logger.info(f"    ===== _validate_invoice_line: {self}")
        
        units = ['Al', 'Alc', 'Cm', 'I', 'Os', 'Sp', 'Spe', 'St', 'd', 'm', 'kg', 's', 'A', 'K', 'mol', 'cd', 'm²', 'm³', 'm/s', 'm/s²', '1/m', 'kg/m³', 'A/m²', 'A/m', 'mol/m³', 'cd/m²', '1', 'rad', 'sr', 'Hz', 'N', 'Pa', 'J', 'W', 'C', 'V', 'F', 'Ω', 'S', 'Wb', 'T', 'H', '°C', 'lm', 'lx', 'Bq', 'Gy', 'Sv', 'kat', 'Pa·s', 'N·m', 'N/m', 'rad/s', 'rad/s²', 'W/m²', 'J/K', 'J/(kg·K)', 'J/kg', 'W/(m·K)', 'J/m³', 'V/m', 'C/m³', 'C/m²', 'F/m', 'H/m', 'J/mol', 'J/(mol·K)', 'C/kg', 'Gy/s', 'W/sr', 'W/(m²·sr)', 'kat/m³', 'min', 'h', 'd', 'º', '´', '´´', 'L', 't', 'Np', 'B', 'eV', 'u', 'ua', 'Unid', 'Gal', 'g', 'Km', 'Kw', 'ln', 'cm', 'mL', 'mm', 'Oz', 'Otros']
        service_units = ['Os','Sp','Spe','St','h']

        for line in self.invoice_line_ids:
            if line.display_type in ["line_section", "line_note"]:
                _logger.info(f"    ==== Skipping {line.display_type}: {line.name}")
                continue
            if line.name in [None, False, ""]:
                msg1 = f"La línea {line.sequence - 99} o {line.sequence - 98} no tiene descripción "
                raise exceptions.UserError( msg1 )

            # if len(line.name) > 200:
            #     raise exceptions.UserError(("La descripción del producto {0} no puede ser mayor a 200 caracteres".format(line.name)))
            # if line.product_id:
            #     if line.product_id.type == 'service':
            #         if line.product_uom_id.uom_mh not in service_units:
            #             raise exceptions.UserError(("1 La unidad de medida {0} no corresponde a una unidad valida para un servicio ! configure el campo Unidad Medida MH en la Unidad {1}".format(line.product_uom_id.uom_mh,line.product_uom_id.name)))
            #     else: 
            #         pass
            #         # if line.product_uom_id.uom_mh not in units:
            #         #     raise exceptions.UserError(("2 La unidad de medida {0} no corresponde a una unidad valida en el ministerio de hacienda! configure el campo Unidad Medida MH en la Unidad {1}".format(line.product_uom_id.uom_mh,line.product_uom_id.name)))   
            # else:
            #     if line.product_uom_id.uom_mh not in units:
            #             raise exceptions.UserError(("3 La unidad de medida {0} no corresponde a una unidad valida en el ministerio de hacienda! configure el campo Unidad Medida MH en la Unidad {1}".format(line.product_uom_id.uom_mh,line.product_uom_id.name)))   

            # if not line.product_id.cabys_code_id:
            #     raise exceptions.UserError(("El producto {0} no contiene código CABYS".format(line.product_id.name)))


            if line.tax_ids:

               for tax_id in line.tax_ids:

                  if tax_id.type == 'OTHER':
                     if not tax_id.tipo_documento:
                        raise exceptions.UserError(("CONFIGURE el TIPO de DOCUMENTO de OTROS CARGOS  en Accounting/Configuration/Taxes"))
                        return
                  else:
                     if not tax_id.codigo_impuesto:
                        raise exceptions.UserError(("CONFIGURE el TIPO de IMPUESTO en Accounting/Configuration/Taxes"))
                        return

                     if not tax_id.tarifa_impuesto:
                        raise exceptions.UserError(("Configure la TARIFA de IMPUESTO en Accounting/Configuration/Taxes"))
                        return

           
    def validar_datos_factura(self):
            _logger.info(f"    ===== validar_datos_factura: {self} {self.name}")
            fe_version = self.company_id.fe_version
            
            if len( self.name ) != 20:
                return
            msg = ''
            #_logger.info(f"DEF545 {self.name} url: {self.company_id.fe_url_server}")
            doc_fields = [  'id', 'name', 'partner_id', 'state', 'move_type', 'ref',
                            'invoice_payment_term_id', 'country_code', 'currency_id',
                            'fe_clave', 'fe_doc_type', 'fe_payment_type', 'fe_receipt_status',
                            'fe_activity_code_id', 'fe_doc_ref', 'fe_tipo_documento_referencia',
                            'fe_informacion_referencia_codigo', 'fe_informacion_referencia_fecha',
                         ]
            data = self.search_read([
                ('id', '=', self.id)
            ],doc_fields)
            if len(data) != 1:
                raise ValidationError("Error: Multiple Records Found: {data}")
            else:
                data = data[0]

            data['fe_version'] = self.company_id.fe_version
            data['partner_country_code'] = self.partner_id.country_id.code
            data['partner_state_fe_code'] = self.partner_id.state_id.fe_code
            data['partner_canton_fe_code'] = self.partner_id.canton_id.code
            data['partner_distrito_fe_code'] = self.partner_id.distrito_id.code

            if fe_version == "4.3":
                data['partner_barrio_fe_code'] = self.partner_id.barrio_id.code
            elif fe_version == "4.4":
                data['partner_barrio_fe_str'] = self.partner_id.barrio_str
            else:
                msg = f"Unknown fe_version: {fe_version}"
                raise ValidationError( msg )
            
            data['fe_proveedor_sistemas'] = self.company_id.fe_proveedor_sistemas
            
            url = f'{self.company_id.fe_url_server}'.replace('/api/v1/billing/','')
            url += '/api/v1/validate'
            
            header = { 'Content-Type': 'application/json', }
            response = requests.post(url,
                            headers = header,
                            data = json.dumps(data, default=str),
                            timeout=15)

            try:
                msg_errors = response.json().get('result').get('is_valid')
            except:
                raise ValidationError(f"Error Server-Side: \n{response.text}")
            
            if len(msg_errors) > 0:
                for msg_error in msg_errors:
                    msg += (msg_error + "\n")
            
            if self.name[8:10] != '08':
                if len(self.partner_id.country_id) == 0 or self.partner_id.country_id.code == "CR":
                    if self.partner_id.state_id:
                        if not self.partner_id.state_id.fe_code:
                            msg += 'En el Cliente, el codigo para factura electronica de la provincia es requerida \n'

                        if not self.partner_id.canton_id:
                            msg += 'En el Cliente, el canton es requerido \n'

                        if not self.partner_id.distrito_id:
                            msg += 'En el Cliente, el distrito es requerido \n'

                        if not self.partner_id.street:
                            msg += 'En el Cliente, el campo otras señas es requerido \n'

            if not self.fe_activity_code_id:
                msg += 'Falta la actividad económica \n'
            elif len(self.fe_activity_code_id.code) != 6:
                msg += 'El codigo de la actividad económica debe ser de un largo de 6 \n'
            
            if not self.invoice_payment_term_id.payment_term_hacienda:
                msg += 'En el plazo de pago falta el plazo credito hacienda \n'
            elif len(self.invoice_payment_term_id.payment_term_hacienda) > 10:
                msg += 'El nombre del plazo de pago debe ser menor aun largo de 10 \n'
                
            if not self.name:
                msg += 'El documento no contiene numero consecutivo \n'
            elif len(self.name) != 20:
                msg += 'El consecutivo del documento debe ser de un largo de 20 \n'
            
            if not self.fe_clave:
                msg += 'El documento no contiene clave \n'

            elif len(self.fe_clave) != 50:
                msg += 'La clave tiene que tener un largo de 50 \n'
            
            if not self.fe_fecha_emision:
                msg += 'Falta la fecha de emisión \n'
                
            if not self.invoice_payment_term_id.fe_condition_sale:
                msg += 'Falta definir en el plazo de pago la condición de venta\n'
            
            if not self.fe_payment_type:
                msg += 'Falta el tipo de pago \n'
                
            if not self.fe_receipt_status:
                msg += 'Falta la situación del comprobante \n'
            
            #if self.name[8:10] == '03' or self.name[8:10] == '02':
                #if not self.fe_doc_ref:
                #    msg += 'Falta el documento de referencia \n'
                #if not self.fe_tipo_documento_referencia:
                #    msg += 'Falta el tipo documento referencia \n'
                #if not self.fe_informacion_referencia_codigo:
                #    msg += 'Falta el codigo referencia \n'
                #if not self.ref:
                #    msg += 'Falta la razón en el campo referencia \n'
            
                
            if not self.company_id.company_registry:
                msg += 'En compañia, falta el campo registro de la compañia \n'
            
            if not self.company_id.fe_comercial_name:
                msg += 'En compañia, falta el campo nombre comercial \n'
            if not self.company_id.fe_identification_type:
                msg += 'En compañia, falta el tipo de identificación \n'
            if not self.company_id.vat:
                msg += 'En compañia, falta el campo NIF \n'
            elif len(self.company_id.vat) < 9 and len(self.company_id.vat) >12:
                msg += 'En compañia, el largo del NIF debe ser entre 9 y 12 \n'
                
                
             #Docuemento tipo 08 factura de proveedor regimen simplificado   
            if self.name[8:10] == '08':
                
                if not self.partner_id.state_id:
                     msg += 'En el proveedor, la provincia es requerida \n'
                
                elif not self.partner_id.state_id.fe_code:
                     msg += 'En el proveedor, el codigo para factura electronica de la provincia es requerida \n'

                if not self.partner_id.canton_id:
                    msg += 'En el proveedor, el canton es requerido \n'
                    
                if not self.partner_id.distrito_id:
                    msg += 'En el proveedor, el distrito es requerido \n'

                if not self.partner_id.street:
                    msg += 'En el proveedor, el campo otras señas es requerido \n'
                    
            
            
            if not self.company_id.state_id:
                 msg += 'En compañia, la provincia es requerida \n'
            elif not self.company_id.state_id.fe_code:
                 msg += 'En compañia, el codigo para factura electronica de la provincia es requerida \n'
                    
            if not self.company_id.canton_id:
                msg += 'En compañia, el canton es requerido \n'
                
            if not self.company_id.distrito_id:
                    msg += 'En compañia, el distrito es requerido \n'
            
            if not self.company_id.street:
                msg += 'En compañia, el campo otras señas es requerido \n'
            
            if not self.company_id.phone:
                msg += 'En compañia, falta el numero de teléfono \n'
            elif len(self.company_id.phone) < 8 and len(self.company_id.phone) > 20:
                 msg += 'En compañia, el numero de teléfono debe ser igual o mayor que 8 y menor que 20 \n'
            #elif not re.search('^\d+$',self.company_id.phone): #En otra parte se quitan los caracteres especiales
            #    msg += 'En compañia, el numero de teléfono debe contener solo numeros \n'
            
            if self.company_id.fe_fax_number:
                if len(self.company_id.fe_fax_number)  < 8 and len(self.company_id.fe_fax_number) > 20:
                    msg += 'En compañia, el numero de fax debe ser igual o mayor que 8 y menor que 20 \n'
            
            if not self.company_id.email:
                 msg += 'En compañia, el correo electronico es requerido \n'
            
            if  self.name[8:10] not in ['03', '04', '09']:
            
                if not self.partner_id.fe_identification_type:
                    msg += 'En el cliente, falta el tipo de identificación \n'

                if not self.partner_id.vat:
                    msg += 'En el cliente, falta el campo NIF \n'
                
            elif len(self.company_id.vat) < 9 and len(self.company_id.vat) >12:
                msg += 'En el cliente, el largo del NIF debe ser entre 9 y 12 \n'
            
            if self.partner_id.phone:
                if len(self.partner_id.phone) < 8 and len(self.partner_id.phone) > 20:
                  msg += 'En el cliente, el numero de teléfono debe ser igual o mayor que 8 y menor que 20 \n'
            
            if self.partner_id.fe_fax_number:
                if len(self.partner_id.fe_fax_number)  < 8 and len(self.partner_id.fe_fax_number) > 20:
                   msg += 'En el cliente, el numero de fax debe ser igual o mayor que 8 y menor que 20 \n'
            
            if not self.partner_id.email and self.name[8:10] not in ['03', '04']:
                 msg += 'En el cliente, el correo electrónico es requerido \n'
            
            #_logger.info(f"DEF734 {self} - {self.name[8:10]}")
            #if self.name[8:10] in ['02', '03'] and self.fe_informacion_referencia_fecha == False:
            #    msg += 'La Fecha de información de referencia hace falta\n'
            
            if msg:
                self.write_chatter("Errores:\n" + msg)
                raise ValidationError("Errores:\n" + msg)

            
    
    def _generar_clave(self):
        _logger.info(f"    ===== _generar_clave self: {self} name: {self.name}\n")
        
        if len( self.name ) != 20:
            return

        invoice_date = self.invoice_date
        if invoice_date: 
            document_date = datetime.strptime(str(self.invoice_date),'%Y-%m-%d')
        else:
            document_date = datetime.strptime(str(self.date),'%Y-%m-%d')
        _logger.info(f"DF791 document_date: {document_date}")
        
        
        if self.fe_doc_type != "MensajeReceptor":
            country_code = self.company_id.country_id.phone_code
            vat = self.company_id.vat or ''
            vat = vat.replace('-','')
            vat = vat.replace(' ','')
            vat_complete = "0" * (12 - len(vat)) + vat
            epoch = str( datetime.utcnow().timestamp() )[2:10]
            clave = str(country_code) + document_date.strftime("%d%m%y") \
                + str(vat_complete) + str(self.name) + str(self.fe_receipt_status or '1') \
                + str(epoch)
        _logger.info(f"DEF803 clave: {clave} ======")
        self.fe_clave = clave

    def action_post(self,validate = True):
        _logger.info(f"===== action_post self: {self} validate: {validate}\n")
        
        for s in self:
            _logger.info(f"    ===== action_post self: {s} move_type: {self.move_type} fe_invoice_type: {s.fe_doc_type} fe_msg_type: {s.fe_msg_type}\n    Name: {s.name}\n")

            _logger.info(f"    ===== journal_id refund_sequence: {s.journal_id.refund_sequence}\n")
            
            _logger.info(f"    ===== sequence_number: {s.sequence_number} - sequence_prefix: {s.sequence_prefix}")
            # STOP795
            if s.company_id.country_id.code != 'CR' or s.fe_doc_type == False or validate == False:
                _logger.info(f"    Not Electronic Invoice or validate False sequence_fe {s.journal_id.sequence_fe}")
                _logger.info(f"    Not Electronic Invoice or validate False sequence_nd {s.journal_id.sequence_nd}")
                _logger.info(f"    Not Electronic Invoice or validate False sequence_nc {s.journal_id.sequence_nc}")
                _logger.info(f"    Not Electronic Invoice or validate False sequence_te {s.journal_id.sequence_te}")
                _logger.info(f"    Not Electronic Invoice or validate False fe_doc_type {s.fe_doc_type}")
                _logger.info(f"    Not Electronic Invoice or validate False move_type {s.move_type} ")
                
                if s.fe_doc_type == False \
                and (      len(s.journal_id.sequence_fe) != 0
                        or len(s.journal_id.sequence_nd) != 0
                    ):
                    
                    msg = f'Error: El diario "{s.journal_id.name}" es solo para Documentos Electrónicos'
                    msg = msg + f"\nSeleccione el tipo de documento correspondiente"
                    msg = msg + f"\nEn caso de ser necesario, vaya a Diarios y configure un nuevo diario"
                    raise ValidationError(msg)
                
                res = super(AccountMoveFunctions, s).action_post()
                return res
        
            elif s.move_type == "out_invoice" and s.fe_doc_type in ["NotaCreditoElectronica", "MensajeReceptor", "FacturaElectronicaCompra"]:
                msg = f'Error: El Tipo de Documento: {s.fe_doc_type} no es válido'
                raise ValidationError(msg)
            
            if s.company_id.country_id.code == 'CR' and s.fe_doc_type != False:
                
                if validate:
                    if s.fe_msg_type != '3':
                        log.info('--> 1570130084')
                        '''
                        for item in s.invoice_line_ids:
                            
                            if item.price_subtotal == False:
                                _logger.info(f"DEF799 {item} {item.price_subtotal}")
                                return {
                                        'type': 'ir.actions.act_window',
                                        'name': '¡Alerta!',
                                        'res_model': 'confirm.message',
                                        'view_type': 'form',
                                        'view_mode': 'form',
                                        'views': [(False, 'form')],
                                        'target': 'new',
                                        'context': {'invoice': s.id}
                                }
                        '''
                        #es mensaje de aceptacion??
                        #_logger.info(f"DEF771 sequence: {s.journal_id.sequence}")
                        
                        if s.fe_doc_type == "FacturaElectronica":
                            sequence = s.journal_id.sequence_fe
                        elif s.fe_doc_type == "NotaDebitoElectronica":
                            sequence = s.journal_id.sequence_nd
                        elif s.fe_doc_type == "NotaCreditoElectronica":
                            sequence = s.journal_id.sequence_nc
                        elif s.fe_doc_type == "TiqueteElectronico":
                            sequence = s.journal_id.sequence_te
                        elif s.fe_doc_type == "FacturaElectronicaExportacion":
                            sequence = s.journal_id.sequence_fee
                        elif s.fe_doc_type == "FacturaElectronicaCompra":
                            sequence = s.journal_id.sequence_fec
                        elif s.fe_doc_type == "ReciboElectronicoPago":
                            _logger.info(f"DEF884 ReciboElectronicoPago Omitido ====")
                            sequence = s.journal_id.sequence_rep
                            if len(sequence) > 0:
                                msg1 = "Modulo Recibo Electronico Pago Deshabilitado"
                                raise ValidationError( msg1 )
                        else:
                            sequence = False
                        
                        _logger.info(f"DEF788 sequence: {s.name}")
                        
                        if sequence == False:
                            msg = f'Falta configurar el número consecutivo en el diario/journal: {s.journal_id.name} para {s.fe_doc_type}'
                            raise exceptions.UserError((msg))                         
                        elif sequence.prefix == False:
                            msg = f'Falta configurar el prefijo en la secuencia: {sequence.name} para {s.fe_doc_type}'
                            if s.fe_doc_type == "ReciboElectronicoPago":
                                _logger.info(f"DEF897 ReciboElectronicoPago Omitido ====")
                                pass
                            else:
                                raise exceptions.UserError((msg))
                        elif len(sequence.prefix) >= 10:
                            
                            _logger.info(f"DEF811 sequence: {sequence} / sequence_name: {sequence.name}")
                            _logger.info(f"DEF812 prefix: {sequence.prefix}")
                            
                            if sequence.prefix[8:10] == '05':
                                    if s.fe_xml_supplier == False:
                                        msg = 'Falta el XML del proveedor'
                                        raise exceptions.UserError((msg))
                                    if s.fe_msg_type == False:
                                        msg = 'Falta seleccionar el mensaje: Acepta, Acepta Parcial o Rechaza el documento'
                                        raise exceptions.UserError((msg))

                                    bill_dic = s.convert_xml_to_other(s.fe_xml_supplier, type_dest="dict")
                                    total = bill_dic['FacturaElectronica']['ResumenFactura']['TotalComprobante']
                                    if float(total) != s.amount_total:
                                        return {
                                            'type': 'ir.actions.act_window',
                                            'name': '¡Alerta!',
                                            'res_model': 'confirm.alert',
                                            'view_type': 'form',
                                            'view_mode': 'form',
                                            'views': [(False, 'form')],
                                            'target': 'new',
                                            'context': {'invoice': s.id}
                                        }
                    else:

                        if s.fe_msg_type == False:
                            msg = 'Falta seleccionar el mensaje: Acepta, Acepta Parcial o Rechaza el documento'
                            raise exceptions.UserError((msg))
                        else:
                            if s.fe_detail_msg == False and  s.fe_msg_type != '1':
                                msg = 'Falta el detalle mensaje'
                                raise exceptions.UserError((msg))
                            if s.fe_msg_type == '3':
                                if s.amount_total > 0:
                                    raise exceptions.UserError('Esta factura fue rechazada, por lo tanto su total no puede ser mayor a cero')
                
                #if s.fe_doc_type in ['NotaDebitoElectronica', 'NotaCreditoElectronica'] and s.fe_informacion_referencia_fecha == False:
                #    raise ValidationError(f'  Error: Fecha de Información de Referencia está pendiente')
                    
                date_temp = s.invoice_date 
                
                activity_codes = self.env['activity.code'].search([('company_id', '=', s.company_id.id)])
                
                if len(activity_codes) == 1:
                    s.fe_activity_code_id = activity_codes.id
                
                if s.name in ["", "/", False] and len(sequence) > 0:
                    s.name = sequence._next_do()
                
                res = super(AccountMoveFunctions, s).action_post()

                if s.fe_doc_type == "ReciboElectronicoPago":
                    _logger.info(f"DEF963 ReciboElectronicoPago Omitido por desarrollo ===============")
                    pass
                else:
                    s.write({ 'sequence_prefix': sequence._get_prefix_suffix()[0]  })
                
                _logger.info(f"DEF838 after action post=== res.name: {s.name} prefix: {s.sequence_prefix}")
                
                tz = pytz.timezone('America/Costa_Rica')
                
                if not date_temp:
                    s.fe_fecha_emision = datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S")
                    s.invoice_date = s.fe_fecha_emision
                else:
                    s.fe_fecha_emision = '{0} {1}'.format(date_temp,datetime.now(tz=tz).strftime("%H:%M:%S"))
                
                s._validate_company()
                if s.name[8:10] != '05':
                    if s.fe_clave in [False, None, ""]:
                        s._generar_clave()
                
                log.info('--->Clave %s',s.fe_clave)
                
                s.validar_datos_factura()
                #s.validacion()
                s._validate_invoice_line()
                _logger.info(f"DEF844 res.name: {s.name} {s.sequence_prefix}")
            else:
                log.info('--> 1575061637')
                res = super(AccountMoveFunctions, s).action_post()

            invoice_date_str = s.invoice_date.strftime('%d%m%y')
            fe_clave_date = s.fe_clave[3:9]
            if invoice_date_str != fe_clave_date:
                _logger.info(f"    ===== Re-Generating fe_clave because:\n    invoice_date: {invoice_date_str} is different from fe_clave_date: {fe_clave_date}")
                s._generar_clave()
    
    def get_invoice(self, vals={}):
        _logger.info(f"    ==== get_invoice: {self}")
        for s in self:
            if not s.fe_server_state:
                raise exceptions.UserError('Porfavor envie el documento antes de consultarlo')
            if s.state == 'draft':
              raise exceptions.UserError('VALIDE primero este documento')

            if not 'http://' in s.company_id.fe_url_server and  not 'https://' in s.company_id.fe_url_server:
               raise ValidationError("El campo Server URL en comapañia no tiene el formato correcto, asegurese que contenga http:// o https://")

            if s.name[8:10] == "05":
               if not s.fe_clave:
                  log.info("soy un documento 05 sin clave {}".format(s.name))
               url = s.company_id.fe_url_server+'{0}'.format(s.fe_clave+'-'+s.name)
            else:
               url = s.company_id.fe_url_server+'{0}'.format(s.fe_clave)

            header = {'Content-Type':'application/json'}
            
            try:
                r = requests.get(url, headers = header, data=json.dumps({}))
            except Exception as ex:
                _logger.info(f"Error al conectarse url: {url}")
                if 'Name or service not known' in str(ex.args):
                    raise ValidationError('Error al conectarse con el servidor! valide que sea un URL valido ya que el servidor no responde')
                else:
                    raise ValidationError(ex) 

            data = r.json()
            log.info('-->1569447795 result')
            
            #alamacena la informacion suministrada por el servidor
            if data.get('result'):

                if data.get('result').get('error'):
                    
                   s.write_chatter(data['result']['error'])
                   raise ValidationError( data['result']['error'] )
                else:
                   params = {}
                   
                   if s.fe_server_state != data['result']['ind-estado']:
                       params['fe_server_state'] = data['result']['ind-estado']

                   if s.fe_name_xml_sign in [None, False, ""]:
                      params['fe_name_xml_sign'] = data['result']['nombre_xml_firmado']
                      params['fe_xml_sign'] = data['result']['xml_firmado']
                   
                   if s.fe_name_xml_hacienda in [None, False, ""]:
                      params['fe_name_xml_hacienda'] = data['result']['nombre_xml_hacienda']
                      params['fe_xml_hacienda'] = data['result']['xml_hacienda']
                   
                   if s.fe_server_state:
                       params['fe_server_state'] = data['result']['ind-estado']
                   
                   if len(params) == 0:
                      msg = f"  Nothing FE value to Update in Record: {s.name}"
                      _logger.info( msg )
                      raise ValidationError( msg )
                   else:
                      s.update(params)

                      mail_template_name = vals.get('mail_template')
                      if mail_template_name in [None, False, ""]:
                          default_mail_template_ref = 'account.email_template_edi_invoice'
                          _logger.info(f"    Using Default mail template name: {default_mail_template_ref}")
                          mail_template_id = self.env.ref( default_mail_template_ref, raise_if_not_found=False )
                      else:
                          mail_template_id = self.env['mail.template'].search([
                                  ('name', '=', mail_template_name )
                              ])
                      
                      if len(mail_template_id) == 1:
                          _logger.info(f"    ==== Sending emails for: {s} {s.name} with template: {mail_template_id}")

                          data_to_send = {
                                  'move_ids': [(4, s.id)],
                                  'mail_template_id': mail_template_id.id
                              }
                          send_id = self.env['account.move.send'].create( data_to_send )
                          send_id.action_send_and_print()
                          send_id.unlink()
                      else:
                          _logger.info(f"    ==== NOT Sending emails for: {s} {s.name}")
                          pass
                   
                   if s.fe_server_state == "rechazado":
                       s.button_draft()
                       s.button_cancel()
    
    def _get_pdf_bill(self,id):
        _logger.info(f"    ===== _get_pdf_bill self: {self} id: {id}")
        ctx = self.env.context.copy()
        ctx.pop('default_move_type', False)
        _logger.info(f"        ==== ctx: \n{ctx}")
        
        pdf = self.env.ref('account.account_invoices').with_context(ctx)._render( 'account.account_invoices', [id] )
        pdf64 = base64.b64encode(pdf[0]).decode('utf-8')
        return pdf64


    @api.model
    def cron_get_server_bills(self, vals={}):
        _logger.info(f"    ===== cron_get_server_bills self: {self}")
        '''
        # Format of the cronjob to send automatically the emails
        model.cron_get_server_bills({
            "mail_template": "Invoice: Sending"
        })
        '''
        
        list = self.env['account.move'].search(
            [   ('fe_server_state','in',['enviado a procesar', 'enviado Hacienda']),
                ('fe_doc_type', 'not in', [None, False, ""])
            ],
            order='id')
        
        _logger.info(f"    ==== Records list: \n{list}")
        
        for item in list:
            if item.fe_clave:
                log.info(f" Get server record {item.name}")
                item.get_invoice(vals)
                
            else:
                log.info(' item name no tiene clave %s',item.name)
    
    def write_chatter(self,body):
        _logger.info(f"DEF906 =====")
        log.info('--> write_chatter')
        chatter = self.env['mail.message']
        chatter.create({
                        'res_id': self.id,
                        'model':'account.move',
                        'body': body,
                       })
    
    def _cr_xml_factura_electronica(self):
        _logger.info(f"    ===== _cr_xml_factura_electronica self: {self}")
        
        for s in self:
            #changed s.invoice to invoice_data
            fe_version = s.company_id.fe_version

            if fe_version in ["4.3"]:
                msg1 = f"Version de Hacienda {fe_version} ya no está activa"
                raise ValidationError( msg1 )
            elif fe_version not in ["4.3", "4.4"]:
                msg = f"Unknown fe_version: {fe_version}"
                raise ValidationError( msg )
            else:
                pass
            
            invoice_data = {}
            invoice_data.update({'fe_version':s.company_id.fe_version})
            invoice_data[s.fe_doc_type] = {}
            invoice_data[s.fe_doc_type].update({'Clave':s.fe_clave})
            
            if fe_version == "4.4":
                invoice_data[s.fe_doc_type].update({'ProveedorSistemas':s.company_id.fe_proveedor_sistemas})

                if s.fe_doc_type in ["FacturaElectronicaCompra"]:
                    CodigoActividadEmisor = s.fe_partner_activity_code_id.code  # contact
                    CodigoActividadReceptor = s.fe_activity_code_id.code        # company system
                else:
                    CodigoActividadEmisor = s.fe_activity_code_id.code  # company system
                    CodigoActividadReceptor = s.fe_partner_activity_code_id.code # contact


                _logger.info(f"    ==== CodigoActividadEmisor: {CodigoActividadEmisor}")
                _logger.info(f"    ==== CodigoActividadReceptor: {CodigoActividadReceptor}")
                invoice_data[s.fe_doc_type].update({'CodigoActividadEmisor': CodigoActividadEmisor}) # company system
                invoice_data[s.fe_doc_type].update({'CodigoActividadReceptor': CodigoActividadReceptor}) # contact
            elif fe_version == "4.3":
                invoice_data[s.fe_doc_type].update({'CodigoActividad':s.fe_activity_code_id.code})
            
            invoice_data[s.fe_doc_type].update({'NumeroConsecutivo':s.name})

            _logger.info(f"    ==== fe_fecha_emision: {s.fe_fecha_emision} ===")
            invoice_data[s.fe_doc_type].update({
                'FechaEmision':s.fe_fecha_emision.split(' ')[0]+'T'+s.fe_fecha_emision.split(' ')[1]+'-06:00'
            })
            
            invoice_data[s.fe_doc_type].update({'Emisor':{
                'Nombre':s.company_id.company_registry
            }})
            invoice_data[s.fe_doc_type]['Emisor'].update({
            'Identificacion':{
                'Tipo': s.company_id.fe_identification_type or None,
                'Numero':s.company_id.vat.replace('-','').replace(' ','') or None,
            },
            })
            
            Registrofiscal8707 = s.company_id.fe_registro_fiscal_8707
            if Registrofiscal8707:
                invoice_data[s.fe_doc_type]['Emisor'].update({'Registrofiscal8707':Registrofiscal8707})
    
            if s.company_id.fe_comercial_name:
                invoice_data[s.fe_doc_type]['Emisor'].update({'NombreComercial':s.company_id.fe_comercial_name})
            
            invoice_data[s.fe_doc_type]['Emisor'].update({'Ubicacion':{
            'Provincia':s.company_id.state_id.fe_code,
            'Canton':s.company_id.canton_id.code,
            'Distrito':s.company_id.distrito_id.code,
            }})

            if fe_version == "4.3":
                if s.company_id.barrio_id.code:
                    invoice_data[s.fe_doc_type]['Emisor']['Ubicacion'].update({'Barrio':s.company_id.barrio_id.code})
            elif fe_version == "4.4":
                if s.company_id.barrio_str:
                    invoice_data[s.fe_doc_type]['Emisor']['Ubicacion'].update({'Barrio':s.company_id.barrio_str})
            else:
                msg = f"Unknown fe_version: {fe_version}"
                raise ValidationError( msg )
            
            invoice_data[s.fe_doc_type]['Emisor']['Ubicacion'].update({'OtrasSenas':s.company_id.street})

            if fe_version == "4.4":
                OtrasSenasExtranjero = s.company_id.fe_otras_senas_extranjero    
                if OtrasSenasExtranjero:
                    invoice_data[s.fe_doc_type]['Emisor'].update({'OtrasSenasExtranjero':OtrasSenasExtranjero})
            
            if s.company_id.phone:
                invoice_data[s.fe_doc_type]['Emisor'].update({'Telefono':{
                    'CodigoPais':str(s.company_id.country_id.phone_code),
                    'NumTelefono':s.company_id.phone.replace('-','').replace(' ','').replace('+506','').replace('+',''),
                }})
            if s.env.user.company_id.fe_fax_number:
                invoice_data[s.fe_doc_type]['Emisor'].update({'Fax':{
                    'CodigoPais':str(s.company_id.country_id.phone_code),
                    'NumTelefono':s.company_id.fe_fax_number.replace('-','').replace(' ','').replace('+506','').replace('+',''),
                }})

            invoice_data[s.fe_doc_type]['Emisor'].update({'CorreoElectronico':s.company_id.email})

            invoice_data[s.fe_doc_type].update({'Receptor':{
            'Nombre':s.partner_id.name,
            }})

            if s.partner_id.vat:
                invoice_data[s.fe_doc_type]['Receptor'].update({'Identificacion':{
                    'Tipo':s.partner_id.fe_identification_type,
                    'Numero':s.partner_id.vat.replace('-','').replace(' ','') or None,
                }})

            if s.partner_id.fe_identificacion_extranjero:
                invoice_data[s.fe_doc_type]['Receptor'].update({'IdentificacionExtranjero':s.partner_id.fe_identificacion_extranjero})

            if fe_version == "4.4":
                OtrasSenasExtranjero = s.partner_id.fe_otras_senas_extranjero    
                if OtrasSenasExtranjero:
                    invoice_data[s.fe_doc_type]['Receptor'].update({'OtrasSenasExtranjero':OtrasSenasExtranjero})
        
            if s.partner_id.fe_comercial_name:
                invoice_data[s.fe_doc_type]['Receptor'].update({'NombreComercial':s.partner_id.fe_comercial_name})

            if s.partner_id.state_id.fe_code:
                invoice_data[s.fe_doc_type]['Receptor'].update({'Ubicacion':{
                    'Provincia':s.partner_id.state_id.fe_code or '',
                    'Canton':s.partner_id.canton_id.code or '',
                    'Distrito':s.partner_id.distrito_id.code or '',
                    'OtrasSenas':s.partner_id.street or '',
                }})

            if fe_version == "4.3":
                if  s.partner_id.state_id.fe_code and s.partner_id.barrio_id.code:
                    invoice_data[s.fe_doc_type]['Receptor']['Ubicacion'].update({'Barrio':s.partner_id.barrio_id.code})
            elif fe_version == "4.4":
                if  s.partner_id.state_id.fe_code and s.partner_id.barrio_str:
                    invoice_data[s.fe_doc_type]['Receptor']['Ubicacion'].update({'Barrio':s.partner_id.barrio_str})
            else:
                msg = f"Unknown fe_version: {fe_version}"
                raise ValidationError( msg )
            
            #if s.partner_id.fe_receptor_otras_senas_extranjero:
            #   invoice_data[s.fe_doc_type]['Receptor'].update({'OtrasSenasExtranjero':s.partner_id.fe_receptor_otras_senas_extranjero})

            if s.partner_id.phone:
                invoice_data[s.fe_doc_type]['Receptor'].update({'Telefono':{
                    'CodigoPais':str(s.company_id.country_id.phone_code),
                    'NumTelefono':s.partner_id.phone.replace('-','').replace(' ','').replace('+506','').replace('+','') or None,
                }})

            if s.partner_id.fe_fax_number:
                invoice_data[s.fe_doc_type]['Receptor'].update({'Fax':{
                    'CodigoPais':str(s.company_id.country_id.phone_code),
                    'NumTelefono':s.partner_id.fe_fax_number.replace('-','').replace(' ','').replace('+506','').replace('+',''),
                }})

            if s.partner_id.email:
                invoice_data[s.fe_doc_type]['Receptor'].update({'CorreoElectronico':s.partner_id.email})

            CondicionVenta = s.invoice_payment_term_id.fe_condition_sale
            invoice_data[s.fe_doc_type].update({'CondicionVenta':CondicionVenta})

            if fe_version == "4.4":
                if CondicionVenta in [99, "99"]:
                    invoice_data[s.fe_doc_type].update({'CondicionVentaOtros':s.fe_condicion_venta_otros})
            
            if s.invoice_payment_term_id.payment_term_hacienda:
                invoice_data[s.fe_doc_type].update({'PlazoCredito':s.invoice_payment_term_id.payment_term_hacienda})
            if s.fe_condicion_impuesto:
                invoice_data[s.fe_doc_type].update({'CondicionImpuesto':s.fe_condicion_impuesto})
            
            invoice_data[s.fe_doc_type].update({'MedioPago':s.fe_payment_type})
            
            if s.fe_msg_type:
                invoice_data[s.fe_doc_type].update({'Mensaje':s.fe_msg_type})
                if s.fe_detail_msg:
                    invoice_data[s.fe_doc_type].update({'DetalleMensaje':s.fe_detail_msg})

            inv_lines = []
            NumeroLinea = 1
            arrayCount = 0
            totalSale = 0
            TotalDescuentos = 0
            
            TotalServGravados = 0
            TotalServExentos = 0
            TotalServExonerado = 0
            TotalServNoSujeto = 0
            
            TotalMercanciasGravadas = 0
            TotalMercanciasExentas = 0
            TotalMercExonerada = 0
            TotalMercNoSujeta = 0
            
            TotalGravado = 0
            TotalImpuesto = 0
            TotalOtrosCargos = 0
            OtrosCargos_array = []
            
            for i in s.invoice_line_ids:
                if i.display_type in ["line_section", "line_note"]:
                    _logger.info(f"    ==== Skipping {i.display_type}: {i.name}")
                    continue
                LineaCantidad = 0
                LineaImpuestoTarifa = 0
                LineaMontoDescuento = 0
                MontoTotalLinea = 0
                LineaImpuestoNeto = 0
                MontoExoneracion = 0
                percent = 0
                
                inv_lines.append({'NumeroLinea':NumeroLinea})

                #PartidaArancelaria   #PENDIENTE, Cuando el comprobante es del tipo Exportacion

                #if i.product_id.default_code:
                inv_lines[arrayCount]['PartidaArancelaria'] = i.partida_arancelaria
                inv_lines[arrayCount]['Codigo'] = i.product_id.cabys_code_id.code
                

                if i.product_id.fe_codigo_comercial_codigo:
                    inv_lines[arrayCount]['CodigoComercial'] = {
                        'Tipo':i.product_id.fe_codigo_comercial_tipo,
                        'Codigo':i.product_id.fe_codigo_comercial_codigo,
                    }

                LineaCantidad = round(i.quantity,3)
                inv_lines[arrayCount]['Cantidad'] = '{0:.3f}'.format(LineaCantidad)

                inv_lines[arrayCount]['UnidadMedida'] = i.product_uom_id.uom_mh

                TipoTransaccion = i.fe_tipo_transaccion
                if TipoTransaccion:
                    inv_lines[arrayCount]['TipoTransaccion'] = TipoTransaccion
                
                if i.product_id.fe_unidad_medida_comercial:
                    inv_lines[arrayCount]['UnidadMedidaComercial'] = i.product_id.fe_unidad_medida_comercial
                
                if i.name:
                    inv_lines[arrayCount]['Detalle'] = i.name or None

                if i.fe_numero_vin_o_serie:
                    inv_lines[arrayCount]['NumeroVINoSerie'] = i.fe_numero_vin_o_serie
                    
                if i.fe_registro_medicamento:
                    inv_lines[arrayCount]['RegistroMedicamento'] = i.fe_registro_medicamento

                if len(i.fe_forma_farmaceutica) > 0:
                    inv_lines[arrayCount]['FormaFarmaceutica'] = i.fe_forma_farmaceutica.code
                
                LineaPrecioUnitario = round(i.price_unit,5)
                inv_lines[arrayCount]['PrecioUnitario'] = '{0:.5f}'.format(LineaPrecioUnitario)

                LineaMontoTotal = round((LineaCantidad * LineaPrecioUnitario),5)
                inv_lines[arrayCount]['MontoTotal'] = '{0:.5f}'.format(LineaMontoTotal)

                if i.discount:
                    LineaMontoDescuento = round((LineaMontoTotal * (i.discount/100)),5)
                    LineaNaturalezaDescuento = i.fe_naturaleza_descuento or ""

                    inv_lines[arrayCount]['Descuento'] = {
                        'MontoDescuento':'{0:.5f}'.format(LineaMontoDescuento),
                        'CodigoDescuento': i.fe_codigo_descuento,
                        'CodigoDescuentoOTRO': i.fe_codigo_descuento_otro,
                        'NaturalezaDescuento':LineaNaturalezaDescuento[:80]
                    }
                    TotalDescuentos = round((TotalDescuentos + LineaMontoDescuento),5)

                LineaSubTotal = round((LineaMontoTotal - LineaMontoDescuento),5)
                
                inv_lines[arrayCount]['SubTotal'] = '{0:.5f}'.format(LineaSubTotal)

                if fe_version == "4.4":
                    inv_lines[arrayCount]['IVACobradoFabrica'] = i.fe_iva_cobrado_fabrica
                    inv_lines[arrayCount]['BaseImponible'] = '{0:.5f}'.format(LineaSubTotal)
                
                _logger.info(f"    ==== inv_lines[arrayCount]: \n{inv_lines[arrayCount]}")
                
                if len(i.tax_ids) == 0 and fe_version == "4.4":
                    msg1 = f"1350 Pend. Define Taxes for: {i.name}"
                    raise ValidationError( msg1 )
                
                if len(i.tax_ids) > 0:

                    ## COMIENZA TAXES y OTROS CARGOS

                    for tax_id in i.tax_ids :
                        MontoCargo = 0
                        LineaImpuestoMonto = 0
                        FactorCalculoIVA = None

                        fiscal_position_id = self.fiscal_position_id
                        _logger.info(f"DEF1411 fiscal_position_id: {fiscal_position_id} tax_id: {tax_id} =====")
                        if self.fiscal_position_id.id in tax_id.fiscal_position_ids.ids:
                            fiscal_position_line_ids = tax_id
                        else:
                            fiscal_position_line_ids = []
                        
                        # fiscal_position_line_ids = self.fiscal_position_id.tax_ids.search([
                        #     ('position_id', '=',self.fiscal_position_id.id ),
                        #     ('tax_dest_id','=',tax_id.id)
                        # ])
                        _logger.info(f"DEF1423 fiscal_position_line_ids: {fiscal_position_line_ids} =====")
                        if tax_id.type == 'OTHER': #

                            OtrosCargos_json = { 'TipoDocumento':tax_id.tipo_documento }

                            OtrosCargos_json.update({'Detalle':tax_id.name})

                            OtrosCargos_json.update({'Porcentaje':'{0:.5f}'.format(tax_id.amount)})

                            MontoCargo = LineaMontoTotal * (tax_id.amount/100)

                            OtrosCargos_json.update({'MontoCargo':'{0:.5f}'.format(MontoCargo)})

                            OtrosCargos_array.append(OtrosCargos_json)

                            TotalOtrosCargos += MontoCargo

                        else:
                            
                            if len( fiscal_position_line_ids ) > 0:
                                # old_tax = fiscal_position_line_ids.tax_src_id
                                old_tax = fiscal_position_line_ids.original_tax_ids
                                _logger.info(f"DEF1445 old_tax: {old_tax}")
                                if len(old_tax) > 1:
                                    raise ValidationError(f"Many original taxes, escalate with Factura Electronica Service Provider")
                                
                                LineaImpuestoTarifa = round(old_tax.amount,2)
                                impuesto_data = {
                                    'Codigo':old_tax.codigo_impuesto,
                                    'CodigoTarifa':old_tax.tarifa_impuesto,
                                    'Tarifa':'{0:.2f}'.format(LineaImpuestoTarifa)
                                    }
                                if fe_version == "4.4":
                                    impuesto_data['CodigoTarifaIVA'] = impuesto_data.get('CodigoTarifa')
                                    impuesto_data.pop('CodigoTarifa')
                                    
                                inv_lines[arrayCount]['Impuesto'] = impuesto_data
                                
                                    
                            else:
                                LineaImpuestoTarifa = round(tax_id.amount,2)
                                
                                impuesto_data = {
                                    'Codigo':tax_id.codigo_impuesto,
                                    'CodigoTarifa':tax_id.tarifa_impuesto,
                                    'Tarifa':'{0:.2f}'.format(LineaImpuestoTarifa)
                                    }
                                if fe_version == "4.4":
                                    CodigoImpuestoOTRO = tax_id.fe_codigo_impuesto_otro
                                    if CodigoImpuestoOTRO:
                                        impuesto_data['CodigoImpuestoOTRO'] = CodigoImpuestoOTRO

                                    CodigoTarifaIVA = impuesto_data.get('CodigoTarifa')
                                    if CodigoTarifaIVA:
                                        impuesto_data['CodigoTarifaIVA'] = CodigoTarifaIVA
                                        impuesto_data.pop('CodigoTarifa')

                                    FactorCalculoIVA = tax_id.fe_factor_calculo_iva
                                    if FactorCalculoIVA:
                                        impuesto_data['FactorCalculoIVA'] = FactorCalculoIVA
                                
                                inv_lines[arrayCount]['Impuesto'] = impuesto_data

                            if FactorCalculoIVA:
                                LineaImpuestoMonto = round((LineaSubTotal * FactorCalculoIVA),5)
                            else:
                                LineaImpuestoMonto = round((LineaSubTotal * LineaImpuestoTarifa/100),5)
                            
                            inv_lines[arrayCount]['Impuesto'].update(dict({'Monto':'{0:.5f}'.format(LineaImpuestoMonto)}))

                            if fe_version == "4.4":
                                MontoExportacion = i.fe_monto_exportacion
                                if MontoExportacion:
                                    inv_lines[arrayCount]['Impuesto'].update(dict({'MontoExportacion':'{0:.5f}'.format(MontoExportacion)}))
                            
                            if len( fiscal_position_line_ids ) > 0:
                                percent = fiscal_position_line_ids.original_tax_ids.amount - fiscal_position_line_ids.amount
                                _logger.info(f"DEF1500 percent: {percent}")
                                
                                exoneration = {}
                                if fe_version == "4.3":
                                    exoneration['TipoDocumento'] = self.fiscal_position_id.fiscal_position_type or ''
                                elif fe_version == "4.4":
                                    exoneration['TipoDocumentoEX1'] = self.fiscal_position_id.fiscal_position_type or ''
                                
                                exoneration['NumeroDocumento'] = self.fiscal_position_id.document_number or ''
                                
                                if fe_version == "4.3":
                                    exoneration['NombreInstitucion'] = self.fiscal_position_id.institution_name or False
                                    try:
                                        exoneration['FechaEmision'] = self.fiscal_position_id.issued_date.strftime("%Y-%m-%dT%H:%M:%S-06:00") or ''
                                    except:
                                        pass
                                        
                                elif fe_version == "4.4":
                                    exoneracion_articulo = self.fiscal_position_id.fe_exoneracion_articulo
                                    if exoneracion_articulo: 
                                        exoneration['Articulo'] = exoneracion_articulo
                                    exoneracion_inciso = self.fiscal_position_id.fe_exoneracion_inciso
                                    if exoneracion_inciso:
                                        exoneration['Inciso'] = exoneracion_inciso

                                    exoneracion_codigo_institucion = self.fiscal_position_id.fe_codigo_institucion
                                    if exoneracion_codigo_institucion:
                                        exoneration['NombreInstitucion'] = exoneracion_codigo_institucion

                                    exoneracion_issued_date = self.fiscal_position_id.issued_date
                                    if exoneracion_issued_date:
                                        exoneration['FechaEmisionEX'] = exoneracion_issued_date.strftime("%Y-%m-%dT%H:%M:%S-06:00")
                                
                                if fe_version == "4.3":
                                    exoneration['PorcentajeExoneracion'] =  int(percent) or '0'
                                elif fe_version == "4.4":
                                    exoneration['TarifaExonerada'] =  percent or '0'
                                
                                MontoExoneracion = round(LineaSubTotal * ( percent / 100),5)
                                exoneration['MontoExoneracion'] =  MontoExoneracion

                                tax_origen =  fiscal_position_line_ids.original_tax_ids.amount/100
                                tax_nuevo = fiscal_position_line_ids.amount/100
                                tax_exonerado = tax_origen - tax_nuevo
                                _logger.info(f"DEF1544 tax_exonerado: {tax_exonerado}")
                                
                                if tax_origen == 0:
                                    msg1 = f"Revisar la exoneración, el porcentaje del impuesto original es: {tax_origen}"
                                    raise ValidationError( msg1 )
                                producto_monto_a_gravar = round( (LineaSubTotal * tax_nuevo) / tax_origen, 5)
                                producto_monto_a_exonerar = round( LineaSubTotal - producto_monto_a_gravar, 5)
                                
                                inv_lines[arrayCount]['Impuesto'].update( dict({'Exoneracion': exoneration }) )
                                
                                if percent == 0 and LineaImpuestoTarifa == 0:
                                    raise ValidationError("Error: Revisar Impuestos vrs Posicion Fiscal")
                                
                                if i.product_id.type == 'service':
                                    TotalServExonerado = TotalServExonerado + LineaMontoTotal - producto_monto_a_gravar # LineaSubTotal * ( percent / LineaImpuestoTarifa )
                                else:
                                    TotalMercExonerada = TotalMercExonerada + LineaMontoTotal - producto_monto_a_gravar # LineaSubTotal * ( percent / LineaImpuestoTarifa )

                            LineaImpuestoNeto = round(LineaImpuestoMonto - MontoExoneracion,5) # - LineaImpuestoExoneracion

                            inv_lines[arrayCount]['ImpuestoNeto'] = '{0:.5f}'.format(round(LineaImpuestoNeto,5))

                            
                        #Si esta exonerado al 100% se debe colocar 0-Zero

                    #XXXXXX FALTA TOTAL IVA DEVUELTO

                            TotalImpuesto = round((TotalImpuesto + LineaImpuestoNeto),5)
            
                MontoTotalLinea = round((LineaSubTotal + LineaImpuestoNeto),5)
                inv_lines[arrayCount]['MontoTotalLinea'] = '{0:.5f}'.format(MontoTotalLinea)
                
                if i.product_id.type == 'service':
                    if len( i.tax_ids ) > 1:
                        msg1 = f"1490 - line taxes error: {i.tax_ids}"
                        raise ValidationError( msg1 )
                    elif i.tax_ids:
                        if len( fiscal_position_line_ids ) > 0:
                            TotalServGravados = TotalServGravados + (1-percent/LineaImpuestoTarifa) * LineaMontoTotal
                        elif i.tax_ids.tarifa_impuesto in ["10"]:
                            TotalServExentos = TotalServExentos + LineaMontoTotal
                        elif i.tax_ids.tarifa_impuesto in ["01","11"]:
                            TotalServNoSujeto = TotalServNoSujeto + LineaMontoTotal
                        else:
                            TotalServGravados = TotalServGravados + LineaMontoTotal
                    else:
                        msg1 = f"1500 Pend. Define Taxes for line: {i.name}"
                        raise ValidationError( msg1 )
                else:
                    if i.tax_ids:
                         if len( fiscal_position_line_ids ) > 0:
                            TotalMercanciasGravadas = TotalMercanciasGravadas + (1-percent/LineaImpuestoTarifa) * LineaMontoTotal
                         elif i.tax_ids.tarifa_impuesto in ["10"]:
                             TotalMercanciasExentas = TotalMercanciasExentas + LineaMontoTotal
                         elif i.tax_ids.tarifa_impuesto in ["01","11"]:
                            TotalMercNoSujeta = TotalMercNoSujeta + LineaMontoTotal
                         else:
                            TotalMercanciasGravadas = TotalMercanciasGravadas + LineaMontoTotal #LineaSubTotal
                    else:
                        msg1 = f"1550 Pend. Define Taxes for line: {i.name}"
                        raise ValidationError( msg1 )
               
                NumeroLinea = NumeroLinea + 1
                arrayCount = arrayCount + 1
            
            invoice_data[s.fe_doc_type]['DetalleServicio'] = {'LineaDetalle':inv_lines}
            
            invoice_data[s.fe_doc_type].update({
            'OtrosCargos':OtrosCargos_array
            })

            if s.fe_doc_type in ["FacturaElectronica", "FacturaElectronicaExportacion","FacturaElectronicaCompra", "TiqueteElectronico"]:
                TipoCambio = s.fe_currency_rate
            elif s.fe_doc_type in ["NotaDebitoElectronica", "NotaCreditoElectronica" ]:
                TipoCambio = s.fe_currency_rate_reference
            
            invoice_data[s.fe_doc_type].update(
                {'ResumenFactura':{
                    'CodigoTipoMoneda':{
                        'CodigoMoneda':s.currency_id.name,
                        'TipoCambio':TipoCambio, #'{0:.2f}'.format((s.fe_currency_rate) or None),
                    }
                }})
            
            TotalGravado = TotalServGravados + TotalMercanciasGravadas
            TotalExento = TotalServExentos + TotalMercanciasExentas
            TotalExonerado = TotalServExonerado + TotalMercExonerada
            TotalNoSujeto = TotalServNoSujeto + TotalMercNoSujeta
            
            TotalVenta = TotalGravado + TotalExento + TotalExonerado + TotalNoSujeto  #REVISAR EL EXONERADO SI SE SUMA O RESTA
            TotalVentaNeta = TotalVenta - TotalDescuentos
            
            if TotalServGravados:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalServGravados':'{0:.5f}'.format(TotalServGravados)})
            
            if TotalServExentos:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalServExentos':'{0:.5f}'.format(TotalServExentos)})
            
            if TotalServExonerado:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalServExonerado':'{0:.5f}'.format(TotalServExonerado)})
            
            if TotalServNoSujeto:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalServNoSujeto':'{0:.5f}'.format(TotalServNoSujeto)})
            
            if TotalMercanciasGravadas:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalMercanciasGravadas':'{0:.5f}'.format(TotalMercanciasGravadas)})
            
            if TotalMercanciasExentas:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalMercanciasExentas':'{0:.5f}'.format(TotalMercanciasExentas)})
            
            if TotalMercExonerada:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalMercExonerada':'{0:.5f}'.format(TotalMercExonerada)})
            
            if TotalMercNoSujeta:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalMercNoSujeta':'{0:.5f}'.format(TotalMercNoSujeta)})
            
            if TotalGravado:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalGravado':'{0:.5f}'.format(TotalServGravados + TotalMercanciasGravadas)})
            else:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalGravado':'0'})
            
            if TotalExento:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalExento':'{0:.5f}'.format(TotalServExentos + TotalMercanciasExentas)})
            
            if TotalExonerado:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalExonerado':'{0:.5f}'.format(TotalServExonerado + TotalMercExonerada)})
            
            if TotalNoSujeto:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalNoSujeto':'{0:.5f}'.format(TotalServNoSujeto + TotalMercNoSujeta)})
            
            if TotalVenta:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalVenta':'{0:.5f}'.format(TotalVenta)})
            else:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalVenta':'0'})
            
            if TotalDescuentos:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalDescuentos':'{0:.5f}'.format(TotalDescuentos)})
            
            if TotalVentaNeta:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalVentaNeta':'{0:.5f}'.format(TotalVentaNeta)})
            else:
                invoice_data[s.fe_doc_type]['ResumenFactura'].update({'TotalVentaNeta':'0'})
            
            if TotalImpuesto:
                invoice_data[s.fe_doc_type]['ResumenFactura']['TotalImpuesto'] = '{0:.5f}'.format(TotalImpuesto)
            else:
                invoice_data[s.fe_doc_type]['ResumenFactura']['TotalImpuesto'] = '0'
            
            ##PENDINETE TOTALIVADEVUELTO
            #self.invoice[self.fe_doc_type]['ResumenFactura']['TotalIVADevuelto'] = 'PENDIENTE_TOTAL_IVA_DEVUELTO'     # CONDICIONAL
                #Este campo será de condición obligatoria cuando se facturen servicios de salud y cuyo método de pago sea “Tarjeta”.
                #Se obtiene de la sumatoria del Monto de los Impuestos pagado por los servicios de salud en tarjetas.
                #Es un número decimal compuesto por 13 enteros y 5 decimales.

            if TotalOtrosCargos:
                invoice_data[s.fe_doc_type]['ResumenFactura']['TotalOtrosCargos'] = '{0:.5f}'.format(TotalOtrosCargos)

            TotalComprobante = TotalVentaNeta + TotalImpuesto #+ TotalOtrosCargos - TotalIVADevuelto
            if TotalComprobante:
                
                TotalComprobante_diff_amount_total = abs( TotalComprobante -  s.amount_total )
                _logger.info(f"DEF1630 TotalComprobante_diff_amount_total: {TotalComprobante_diff_amount_total}")
                if abs( TotalComprobante -  s.amount_total ) > 1.00:
                    msg1 = f'Total de la Venta es diferente al monto de Odoo:\n'
                    msg1 += f'{TotalComprobante_diff_amount_total} = {TotalComprobante} - {s.amount_total}\n'
                    msg1 += f'Revise los montos Totales en Odoo'
                    raise ValidationError( msg1 )
                
                invoice_data[s.fe_doc_type]['ResumenFactura']['TotalComprobante'] = '{0:.5f}'.format(TotalComprobante) #'PENDIENTE_TOTAL_Comprobante'
            #SUMA DE: "total venta neta" + "monto total del impuesto" + "total otros cargos" - total IVA devuelto
            else:
                invoice_data[s.fe_doc_type]['ResumenFactura']['TotalComprobante'] ='0'

            if s.name[8:10] == "02" or s.name[8:10] == "03" or  s.name[8:10] == "08":
                if not s.fe_doc_ref:
                    error = True
                    msg = 'Indique el NUMERO CONSECUTIVO de REFERENCIA\n'
                    raise ValidationError( msg )
                else:
                    
                    # if len(s.fe_doc_ref) in [20, 50]:
                    if len(s.fe_doc_ref) > 1:
                        # origin_doc = s.search([('name', '=', s.fe_doc_ref)])
                        # if origin_doc:
                        if s.fe_informacion_referencia_fecha:
                            pass
                        else:
                            msg1 = f"Se requiere la Fecha de Información Referencia"
                            raise ValidationError( msg1 )
                        origin_doc_fe_fecha_emision = s.fe_informacion_referencia_fecha.astimezone( pytz.timezone('America/Costa_Rica') ).isoformat('T')
                        invoice_data[s.fe_doc_type].update({
                            'InformacionReferencia':{
                            'TipoDocIR':s.fe_tipo_documento_referencia,
                            # 'Numero':origin_doc.name,
                            'Numero':s.fe_doc_ref,
                            'FechaEmisionIR': origin_doc_fe_fecha_emision,
                            'Codigo':s.fe_informacion_referencia_codigo or None,
                            'Razon':s.ref,
                            }
                        })
                    else:
                        msg = f'El # de referencia debe tener 20 o 50 digitos\nTexto:\n{s.fe_doc_ref}'
                        raise ValidationError( msg )

            else:
                if s.fe_doc_ref:
                    _logger.info(f"DEF1442 ===================\n")
                    invoice_data[s.fe_doc_type].update({
                        'InformacionReferencia':{
                            'TipoDocIR':s.fe_tipo_documento_referencia,
                            'Numero':s.fe_doc_ref,
                            'FechaEmisionIR': s.fe_informacion_referencia_fecha.astimezone(tz=pytz.timezone('America/Costa_Rica')).isoformat('T'),
                            'Codigo':s.fe_informacion_referencia_codigo or None,
                            'Razon':s.ref,
                        }
                    })
            
            Otros = []
            if s.narration:
                _logger.info(f"    ==== Adding Otros narration")
                Otros.append( f"<OtroTexto>{s.narration}</OtroTexto>" )
            
            if len(s.fe_otros_ids) > 0:
                _logger.info(f"    ==== Adding Otros Texto")
                for fe_otros_id in s.fe_otros_ids:
                    Otros.append( fe_otros_id.otro_xml_str )
            
            if len(Otros) > 0:
                invoice_data[s.fe_doc_type].update({
                    'Otros': Otros
                })
            
            if s.fe_doc_type in ["ReciboElectronicoPago"]:
                pass
            else:
                invoice_data[s.fe_doc_type].update({'PDF':s._get_pdf_bill(s.id)})
            return invoice_data#s.invoice

    @api.model
    def cron_send_json(self):
        _logger.info(f"    ===== cron_send_json")
        offset_time = datetime.now() - timedelta(days=60)
        # _logger.info(f"DEF1748 {offset_time}")
        
        allowed_docs = ['out_invoice', 'out_refund', 'in_invoice']
        fe_server_state = [False, None, 'error']
        invoice_list = self.env['account.move'].search(
            [ ('fe_server_state','in',fe_server_state),
              ('fe_doc_type','!=',False),
              ('state','=','posted'),
              ('move_type','in',allowed_docs),
              ('invoice_date', '>=', offset_time),
            ],
            limit=30,
            order='id')
        
        _logger.info('-->invoice_list %s',invoice_list)
        
        for invoice in invoice_list:
            if invoice.company_id.country_id.code == 'CR' \
            and invoice.journal_id.type in ['sale','purchase']:
                if invoice.fe_xml_hacienda in [False, None, ""]:
                    pass
                else:
                    continue
                _logger.info( f"=> Processing: {invoice.id} {invoice.name} " )
                try:
                    log.info('-->consecutivo %s',invoice.name)
                    invoice.confirm_bill()
                except Exception as ex:
                    invoice.write_chatter(ex)
                    invoice.update({
                        'fe_server_state':'error'
                    })
    
    def mostrar_wizard_nota_debito(self):
        _logger.info(f"DEF1353 =====")
        return {
                'type': 'ir.actions.act_window',
                'name': 'Nota Débito',
                'res_model': 'account.move.debit',
                'view_type': 'form',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'target': 'new',
                'context': {
                    'active_id':self.id,
                    'doc_ref':self.name,
                    'journal_id': self.journal_id.id
                 }
             }
    
    @api.onchange("currency_id","invoice_date")
    def _onchange_currency_rate(self):
        _logger.info(f"DEF1416 ===== _onchange_currency_rate self: {self} comentado por upgrade")  # comentado por upgrade
        #buscar error con respecto a dolares
        '''for s in self:
            log.info('-->577381353')
            if s.currency_id.name == "USD": 
                date = None
                if not s.invoice_date:
                    date = time.strftime("%Y-%m-%d")
                else:
                    date = s.invoice_date 
                                        
                s._rate(date)
        '''
    
    
    @api.onchange("journal_id",)
    def _onchange_journal_id(self):
        _logger.info(f"DEF1432 _onchange_journal_id self: {self} Comentado por Upgrade\nContext: {self._context}\n")
        return
        # default_move_type = self._context.get('default_move_type')
        # _logger.info(f"DEF1434 default_move_type: {default_move_type}\n")
        # if default_move_type == "out_refund":
        #     self.fe_doc_type  = "NotaCreditoElectronica"
        
    @api.model
    def default_fe_in_invoice_type(self):
        msg1 = f"After upgrade\nCommented this method default_fe_in_invoice_type"
        _logger.info( msg1 )
        
        raise ValidationError( msg1 )

    def fe_sequence_get(self, journal_id, fe_doc_type):
        _logger.info(f"DEF1746 journal_id: {journal_id} fe_doc_type: {fe_doc_type}")
        
        sequence = False
        ir_sequence = []
        
        if len( journal_id ) == 1:
            if fe_doc_type == "ReciboElectronicoPago":
                ir_sequence = journal_id.sequence_rep#._next_do()
            
            if len(ir_sequence) == 0:
                msg1 = f"Falta Configurar la secuencia del {fe_doc_type} en el diario: {journal_id.name}\nError:1742"
                raise ValidationError( msg1 )
            else:
                sequence = ir_sequence._next_do()
        
        _logger.info(f"DEF1708 sequence: \n{sequence}\n")
        return sequence
    
    def create(self, vals_lst):
        tz = pytz.timezone('America/Costa_Rica')

        if type(vals_lst) == dict:
            if vals_lst.get('fe_html_sign'): vals_lst['fe_html_sign'] = None
            if vals_lst.get('fe_html_hacienda'):  vals_lst['fe_html_hacienda'] = None
        
        for vals in vals_lst:
            fe_doc_type = False

            try:
                journal_ids = self.env['account.journal'].browse( vals.get('journal_id') )
            except:
                journal_ids = []
            
            # _logger.info(f"DEF1736 journal_ids: \n{journal_ids}\n")
            if len(journal_ids) != 1:
                continue

            name = vals.get('name')
            move_type = vals.get('move_type')

            msg1 = "Comentado por Desarrollo Sequence del ReciboElectronicoPago xxxxx"
            _logger.info(f"DEF1778 {msg1} =======")
            # if move_type == "entry":
            #     fe_doc_type = "ReciboElectronicoPago"
            #     vals['fe_doc_type'] = fe_doc_type
            #     # sequence = journal_ids.sequence_rep 
            #     vals['fe_fecha_emision'] = datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S")
            #     # vals['date'] = datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S")
            #     # result = self.fe_get_sequence(  )
            
            
            
            # if name  in ["", "/", False] and fe_doc_type not in [False]:
            #     vals['name'] = self.fe_sequence_get( journal_ids, fe_doc_type)

        # _logger.info(f"DEF1752 vals_lst: \n{vals_lst}")
        records = super().create( vals_lst )
        
        return records


    def xml_docs_get_html(self):
        _logger.info(f"    ==== xml_docs_get_html: {self} {self.company_id}")
        for record in self:
            output = ED.convert_xml_to_other(self, record.fe_xml_sign, type_dest="html", company_id=self.company_id )
            # _logger.info(f"DEF1810 output: {output}")
            record.fe_html_sign = output
            output = ED.convert_xml_to_other(self, record.fe_xml_hacienda, type_dest="html", company_id=self.company_id  )
            # _logger.info(f"DEF1795 output: {output}")
            record.fe_html_hacienda = output
        return


    def action_reverse(self):
        _logger.info(f"    ==== action_reverse self: {self}")

        output = super().action_reverse()
        
        try:
            context_data = {
                "default_fe_payment_type": self.fe_payment_type,
                "default_payment_term_id": self.invoice_payment_term_id.id,
                "default_fe_receipt_status": self.fe_receipt_status,
            }
        except:
            context_data = {}

        fe_tipo_documento_referencia = False
        if self.fe_doc_type == "FacturaElectronica":
            fe_tipo_documento_referencia = "01"
        elif self.fe_doc_type == "NotaDebitoElectronica":
            fe_tipo_documento_referencia = "02"
        elif self.fe_doc_type == "NotaCreditoElectronica":
            fe_tipo_documento_referencia = "03"
        
        if fe_tipo_documento_referencia not in [False]:
            context_data['default_fe_tipo_documento_referencia'] = fe_tipo_documento_referencia

        if float(self.fe_currency_rate) not in [0.00, 1.00]:
            context_data['default_fe_currency_rate_reference'] = self.fe_currency_rate

        output['context'] = context_data
        return output
        